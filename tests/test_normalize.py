"""입력 정규화 단위 테스트(DB 없이 도는 순수 함수)."""
import unittest

from startup_check.normalize import (
    FLOOR_UNKNOWN,
    Floor,
    extract_area,
    extract_floor,
    match_business,
    parse_address,
    parse_area,
    parse_floor,
    similarity,
)

ALIASES = [
    ("카페", "CAFE"), ("휴게음식점", "CAFE"), ("음식점", "RESTAURANT"), ("주점", "RESTAURANT"),
    ("단란주점", None), ("키즈카페", None), ("노래방", "KARAOKE"), ("코인노래방", "KARAOKE"),
    ("pc방", "PCBANG"), ("인터넷카페", "PCBANG"), ("편의점", "CONVENIENCE"),
]


class FloorTest(unittest.TestCase):
    def test_parse(self):
        cases = {
            "1층": Floor("F", 1), "2F": Floor("F", 2), "지상 3층": Floor("F", 3), "12": Floor("F", 12),
            "지하1층": Floor("B", 1), "지하 2층": Floor("B", 2), "B1": Floor("B", 1), "b2f": Floor("B", 2),
            "반지하": Floor("B", 1), "-1": Floor("B", 1), "모름": FLOOR_UNKNOWN, "미정": FLOOR_UNKNOWN,
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_floor(text), (want, True))

    def test_numbers_and_blank(self):
        self.assertEqual(parse_floor(2), (Floor("F", 2), True))
        self.assertEqual(parse_floor(-1), (Floor("B", 1), True))
        self.assertEqual(parse_floor(None), (None, False))
        self.assertEqual(parse_floor(""), (None, False))
        self.assertEqual(parse_floor("옥상 어딘가"), (None, True))

    def test_extract_from_sentence(self):
        floor, rest = extract_floor("동대문구 샘플로 20 지하1층")
        self.assertEqual(floor, Floor("B", 1))
        self.assertEqual(rest, "동대문구 샘플로 20")
        floor, rest = extract_floor("샘플로 12 2층 노래방")
        self.assertEqual(floor, Floor("F", 2))
        self.assertNotIn("2층", rest)

    def test_labels(self):
        self.assertEqual(Floor("F", 2).label, "2층")
        self.assertEqual(Floor("B", 1).label, "지하 1층")
        self.assertEqual(Floor("B", 1).code, "B1")
        self.assertEqual(FLOOR_UNKNOWN.code, "NA")


class AreaTest(unittest.TestCase):
    def test_units(self):
        self.assertEqual(parse_area("50㎡").m2, 50.0)
        self.assertEqual(parse_area("50 m2").m2, 50.0)
        self.assertEqual(parse_area("15평").m2, 49.59)          # 15 × 400/121
        self.assertEqual(parse_area("15평").note, "15평 → 49.59㎡")
        self.assertEqual(parse_area(85).m2, 85.0)
        self.assertEqual(parse_area("85").note, "단위가 없어 ㎡로 해석")
        self.assertIsNone(parse_area(None))
        self.assertIsNone(parse_area("넓음").m2)
        self.assertIsNone(parse_area("0㎡").m2)

    def test_extract_needs_unit(self):
        area, rest = extract_area("광진샘플로 10 1층 카페 15평")
        self.assertEqual(area.m2, 49.59)
        self.assertNotIn("15평", rest)
        self.assertIsNone(extract_area("샘플로 20")[0])  # 단위 없는 숫자는 주소 번호로 둔다


class BusinessTest(unittest.TestCase):
    def test_longest_alias_wins(self):
        self.assertEqual(match_business("코인 노래방", ALIASES), ("코인노래방", "KARAOKE"))
        self.assertEqual(match_business("휴게음식점", ALIASES), ("휴게음식점", "CAFE"))
        self.assertEqual(match_business("단란주점", ALIASES), ("단란주점", None))
        self.assertEqual(match_business("키즈카페", ALIASES), ("키즈카페", None))
        self.assertEqual(match_business("인터넷카페", ALIASES), ("인터넷카페", "PCBANG"))
        self.assertEqual(match_business("PC 방", ALIASES), ("pc방", "PCBANG"))
        self.assertIsNone(match_business("네일샵", ALIASES))
        self.assertIsNone(match_business("", ALIASES))


class AddressTest(unittest.TestCase):
    def test_road(self):
        pa = parse_address("서울특별시 동대문구 샘플로 20 (샘플동)")
        self.assertEqual((pa.kind, pa.gu, pa.name, pa.main_no, pa.sub_no), ("road", "동대문구", "샘플로", 20, 0))
        pa = parse_address("성동구 성수일로4길 12-3")
        self.assertEqual((pa.kind, pa.name, pa.main_no, pa.sub_no), ("road", "성수일로4길", 12, 3))
        self.assertEqual(parse_address("샘플로123번길 5").name, "샘플로123번길")

    def test_jibun(self):
        pa = parse_address("동대문구 샘플동 20번지")
        self.assertEqual((pa.kind, pa.name, pa.san, pa.main_no), ("jibun", "샘플동", 0, 20))
        pa = parse_address("성동구 성수동1가 12-3")
        self.assertEqual((pa.kind, pa.name, pa.main_no, pa.sub_no), ("jibun", "성수동1가", 12, 3))
        self.assertEqual(parse_address("샘플동 산 7").san, 1)
        self.assertEqual(parse_address("샘플동 산 7").key, "샘플동 산7")

    def test_regions(self):
        self.assertEqual(parse_address("강남구 테헤란로 152").gu, "강남구")
        self.assertEqual(parse_address("부산 중구 중앙대로 1").other_region, "부산")
        self.assertEqual(parse_address("경기도 성남시 분당구 판교로 1").other_region, "경기")
        # 길 이름 속 '세종'·'서울'은 시·도로 보지 않는다
        self.assertIsNone(parse_address("세종대로 110").other_region)
        self.assertEqual(parse_address("서울로 7017").kind, "road")

    def test_typo_and_noise(self):
        pa = parse_address("동대문구 샘플료 20")
        self.assertEqual((pa.kind, pa.name, pa.main_no), ("loose", "샘플료", 20))
        self.assertEqual(parse_address("오늘 서울 날씨 어때?").kind, "none")
        self.assertGreaterEqual(similarity("샘플료", "샘플로"), 0.75)
        self.assertLess(similarity("샘플료", "샘플학교길"), 0.75)

    def test_long_input_is_fast(self):
        import time
        t = time.perf_counter()
        parse_address("가" * 5000 + " 12")
        self.assertLess(time.perf_counter() - t, 1.0)


if __name__ == "__main__":
    unittest.main()
