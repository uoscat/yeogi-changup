"""학교 부지 키우기(06_schools.grow_sites): 맞닿은 학교용지를 반경 안에서만 붙이고, 겹치면 가까운 학교에 준다."""
from __future__ import annotations

import importlib
import unittest

schools = importlib.import_module("pipeline.06_schools")

# 학교용지 다섯 필지가 동서로 붙어 있다: S1 - S2 - S3 - S4 - U(큰 대학 캠퍼스, 대표점이 멀다)
REP = {"S1": (0.0, 0.0), "S2": (50.0, 0.0), "S3": (100.0, 0.0), "S4": (150.0, 0.0), "U": (600.0, 0.0)}
ADJ = {"S1": ["S2"], "S2": ["S1", "S3"], "S3": ["S2", "S4"], "S4": ["S3", "U"], "U": ["S4"]}


class GrowSitesTest(unittest.TestCase):
    def grow(self, growers, radius=200.0, max_parcels=40, big=frozenset()):
        return schools.grow_sites(growers, ADJ, REP, radius, max_parcels, big)

    def test_campus_beyond_radius_is_not_absorbed(self):
        sites, stats = self.grow([("A", "S1", (0.0, 0.0), True)])
        self.assertEqual(sites["A"], ["S1", "S2", "S3", "S4"])
        self.assertEqual(stats["A"], {"far": 1, "given": 0})

    def test_touching_schools_split_land_by_nearest_anchor(self):
        sites, stats = self.grow([("A", "S1", (0.0, 0.0), True), ("B", "S3", (100.0, 0.0), True)])
        self.assertEqual(sites["A"], ["S1", "S2"])  # S2는 두 학교에서 50m로 같아 ID 순서로 A
        self.assertEqual(sites["B"], ["S3", "S4"])
        self.assertEqual(stats["A"]["given"], 2)
        self.assertEqual(stats["B"]["given"], 2)
        # 나눠도 두 학교 부지를 합치면 반경 안 학교용지 전부(보호구역 합집합은 그대로)
        self.assertEqual(sorted(sites["A"] + sites["B"]), ["S1", "S2", "S3", "S4"])

    def test_exempt_level_never_takes_land_from_a_school(self):
        # 유치원(나눠 가지지 않음)이 학교 땅 가운데 있어도 학교 부지는 줄지 않는다
        sites, _ = self.grow([("A", "S1", (0.0, 0.0), True), ("K", "S2", (50.0, 0.0), False)])
        self.assertEqual(sites["A"], ["S1", "S2", "S3", "S4"])
        self.assertEqual(sites["K"], ["S1", "S2", "S3", "S4"])

    def test_own_seed_is_always_kept(self):
        # B의 기준점이 A 씨앗에 더 가까워도 A는 자기 씨앗을 잃지 않는다
        sites, _ = self.grow([("A", "S1", (90.0, 0.0), True), ("B", "S3", (0.0, 0.0), True)])
        self.assertIn("S1", sites["A"])
        self.assertIn("S3", sites["B"])

    def test_big_campus_parcel_is_kept_whole_for_later_clipping(self):
        # 큰 캠퍼스 필지(U)는 대표점이 멀어도 붙이고, 두 학교가 닿으면 둘 다 가진다(나중에 각자 점 주변만 잘라 씀)
        sites, stats = self.grow([("A", "S1", (0.0, 0.0), True), ("B", "S4", (150.0, 0.0), True)], big={"U"})
        self.assertIn("U", sites["A"])
        self.assertIn("U", sites["B"])
        self.assertEqual(stats["A"]["far"], 0)

    def test_parcel_cap_and_order_are_deterministic(self):
        first = self.grow([("A", "S1", (0.0, 0.0), True)], max_parcels=2)
        second = self.grow([("A", "S1", (0.0, 0.0), True)], max_parcels=2)
        self.assertEqual(first, second)
        self.assertEqual(first[0]["A"], ["S1", "S2"])


if __name__ == "__main__":
    unittest.main()


class ClipToCircleTest(unittest.TestCase):
    """큰 캠퍼스 필지를 학교 점 주변만 남기는 자르기(테스트용 순수 백엔드)."""

    def setUp(self):
        from pipeline.geo import PureBackend
        self.be = PureBackend()
        self.square = [[[(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0), (0.0, 1000.0), (0.0, 0.0)]]]

    def test_circle_inside_keeps_about_pi_r_squared(self):
        out = self.be.clip_to_circle(self.square, 500.0, 500.0, 100.0)
        area = self.be.area([out])[0]
        self.assertAlmostEqual(area, 31365.5, delta=1.0)  # 정64각형 넓이(원 넓이 31,415.9보다 약간 작다)

    def test_point_on_edge_keeps_half_disc(self):
        out = self.be.clip_to_circle(self.square, 500.0, -0.0, 100.0)
        self.assertAlmostEqual(self.be.area([out])[0], 31365.5 / 2, delta=1.0)

    def test_no_overlap_is_none(self):
        self.assertIsNone(self.be.clip_to_circle(self.square, 5000.0, 5000.0, 100.0))
