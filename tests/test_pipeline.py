"""실데이터 파이프라인: 원천 파일 모양 두 가지로 00~11 전체 실행(샘플 빌더와 같은 DB), 주소·PNU·열 연결 단위 점검."""
import importlib
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pipeline import bjdong, columns
from pipeline.selftest import make_raw, run_variant
from pipeline import config
from pipeline.util import Ctx, StepError, open_table, resolve_columns

buildings = importlib.import_module("pipeline.03_buildings")
address = importlib.import_module("pipeline.04_address")
run_mod = importlib.import_module("pipeline.run")


def quiet(_msg: str) -> None:
    pass


class PipelineEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_codes_variant_matches_sample_builder(self):
        self.assertEqual(run_variant("codes", self.tmp, say=quiet), [])

    def test_names_variant_matches_sample_builder(self):
        self.assertEqual(run_variant("names", self.tmp, say=quiet), [])

    def test_rebuild_gives_same_fingerprint(self):
        raw = self.tmp / "raw"
        make_raw(raw, "codes")
        prints = []
        for n in (1, 2):
            ctx = Ctx(raw=raw, work=self.tmp / f"w{n}", out=self.tmp / f"o{n}.sqlite", draft=True, backend_name="pure",
                      quiet=True, scenario_out=self.tmp / f"s{n}.json")
            run_mod.run_steps(ctx)
            prints.append(run_mod.fingerprint(ctx.out))
            self.assertEqual((self.tmp / f"s{n}.json").read_bytes(), (self.tmp / "s1.json").read_bytes())
        self.assertEqual(prints[0], prints[1])

    def test_real_mode_refuses_unverified_rules(self):
        raw = self.tmp / "raw"
        make_raw(raw, "codes")
        rules = self.tmp / "rules"
        shutil.copytree(config.RULES_DIR, rules)
        p = rules / "zoning_rule.csv"
        p.write_text(p.read_text(encoding="utf-8") + "생산녹지지역,1종근생,*,가능,,국토계획법 시행령 별표16,https://x,검증 전\n",
                     encoding="utf-8")
        ctx = Ctx(raw=raw, work=self.tmp / "w", out=self.tmp / "o.sqlite", rules=rules, draft=False, backend_name="pure",
                  quiet=True, scenario_out=self.tmp / "s.json")
        with self.assertRaises(StepError) as cm:
            run_mod.run_steps(ctx)
        self.assertIn("--draft", str(cm.exception))
        self.assertFalse(ctx.out.exists(), "규칙 검증 실패면 DB를 만들지 않는다")

    def test_draft_banner_in_report(self):
        run_variant("codes", self.tmp, say=quiet)
        con = sqlite3.connect(self.tmp / "out" / "startup_check_v1.sqlite")
        mode = con.execute("SELECT value FROM build_info WHERE key = 'data_mode'").fetchone()[0]
        con.close()
        self.assertEqual(mode, "DRAFT")
        review = (self.tmp / "work" / "reports" / "scenarios_real_review.md").read_text(encoding="utf-8")
        self.assertIn("※ 시험용 결과예요", review)

    def test_low_join_rate_stops(self):
        raw = self.tmp / "raw"
        make_raw(raw, "codes")
        f = raw / "D3_building" / "mart_djy_03_표제부.csv"
        text = f.read_text(encoding="cp949")
        f.write_text(text.replace(",99900,", ",99800,"), encoding="cp949")  # 법정동 코드를 모두 틀리게
        ctx = Ctx(raw=raw, work=self.tmp / "w", out=self.tmp / "o.sqlite", draft=True, backend_name="pure", quiet=True)
        with self.assertRaises(StepError) as cm:
            run_mod.run_steps(ctx, "00", "03")
        self.assertIn("조인율", str(cm.exception))


class PnuAndAddressTest(unittest.TestCase):
    def test_parse_plat(self):
        p = bjdong.parse_plat("서울특별시 성동구 성수동2가 333-16번지")
        self.assertEqual((p.gu, p.dong, p.san, p.main, p.sub), ("성동구", "성수동2가", False, 333, 16))
        p = bjdong.parse_plat("서울특별시 광진구 능동 산 12")
        self.assertEqual((p.dong, p.san, p.main, p.sub), ("능동", True, 12, 0))
        self.assertIsNone(bjdong.parse_plat("서울특별시 성동구 왕십리로 222"))

    def test_make_pnu_ledger_convention(self):
        self.assertEqual(buildings.make_pnu("11200", "11500", "0", "0333", "0016"), "1120011500103330016")
        self.assertEqual(buildings.make_pnu("11200", "11500", "1", "12", ""), "1120011500200120000")  # 산
        self.assertEqual(buildings.make_pnu("", "1120011500", "0", "333", "16"), "1120011500103330016")  # 10자리 법정동코드
        self.assertIsNone(buildings.make_pnu("11200", "11500", "0", "0", "0"))

    def test_plat_gb_ambiguous_values_try_both(self):
        self.assertEqual(buildings.plat_gb_candidates("1", "", None), ["2", "1"])
        self.assertEqual(buildings.plat_gb_candidates("", "산", None), ["2"])
        self.assertEqual(buildings.plat_gb_candidates("", "블록", None), [])
        self.assertEqual(buildings.plat_gb_candidates("", "", None), ["1"])

    def test_parse_floor(self):
        def g(d):
            return lambda k: d.get(k, "")

        self.assertEqual(buildings.parse_floor(g({"flr_gb_nm": "지하", "flr_no": "1"})), ("지하", 1))
        self.assertEqual(buildings.parse_floor(g({"flr_no": "-2"})), ("지하", 2))
        self.assertEqual(buildings.parse_floor(g({"flr_no_nm": "지1층"})), ("지하", 1))
        self.assertEqual(buildings.parse_floor(g({"flr_gb_cd": "20", "flr_no": "3"})), ("지상", 3))
        self.assertIsNone(buildings.parse_floor(g({"flr_gb_nm": "옥탑", "flr_no": "1"})))

    def test_annex_filter(self):
        self.assertFalse(buildings.is_main_building(lambda k: {"main_atch": "부속건축물"}.get(k, "")))
        self.assertTrue(buildings.is_main_building(lambda k: {"main_atch_cd": "0"}.get(k, "")))
        self.assertFalse(buildings.is_main_building(lambda k: {"main_atch_cd": "1"}.get(k, "")))

    def test_detailed_floor_use_names(self):
        from builder.build_sample_db import classify_use

        self.assertEqual(classify_use("제2종근린생활시설"), "2종근생")
        self.assertEqual(classify_use("일반음식점"), "2종근생")
        self.assertEqual(classify_use("노래연습장"), "2종근생")
        self.assertEqual(classify_use("인터넷컴퓨터게임시설제공업소"), "2종근생")
        self.assertEqual(classify_use("소매점"), "1종근생")
        self.assertEqual(classify_use("휴게음식점", 120.0), "1종근생")
        self.assertEqual(classify_use("휴게음식점", 320.0), "2종근생")  # 300㎡ 이상
        self.assertEqual(classify_use("부동산중개사무소", 25.0), "1종근생")
        self.assertEqual(classify_use("사무소", 80.0), "2종근생")
        self.assertEqual(classify_use("아파트"), "주택")
        self.assertEqual(classify_use("업무시설"), "기타")

    def test_road_address_from_parts(self):
        parts = {"road_name": "왕십리로", "road_main": "222", "road_sub": "", "road_ugrnd": "지상"}
        self.assertEqual(buildings.road_address(lambda k: parts.get(k, ""), "성동구"), "서울특별시 성동구 왕십리로 222")
        parts.update(road_sub="3")
        self.assertEqual(buildings.road_address(lambda k: parts.get(k, ""), "성동구"), "서울특별시 성동구 왕십리로 222-3")
        self.assertEqual(buildings.road_address(lambda k: {"new_plat_plc": "서울특별시 광진구 능동로 120"}.get(k, ""), "광진구"),
                         "서울특별시 광진구 능동로 120")
        self.assertEqual(buildings.road_address(lambda k: "", "성동구"), "")

    def test_representative_building(self):
        scores = {"A": (0, 0.0, 900.0), "B": (1, 120.0, 300.0), "C": (1, 120.0, 500.0)}
        self.assertEqual(address.pick(["A", "B", "C"], scores), "C")  # 근생 있음 → 근생 면적 → 연면적
        self.assertEqual(address.pick(["Y", "X"], {}), "X")  # 정보 없으면 PK 순


class ColumnsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_aliases_and_override(self):
        header = ["관리_건축물대장_PK", "주용도코드명", "대지 위치", "특이한열"]
        col = resolve_columns(header, columns.TITLE, columns.TITLE_REQUIRED, "D3_building", Path("t.csv"), {})
        self.assertEqual((col["bld_pk"], col["main_purps"], col["plat_plc"]), (0, 1, 2))
        col = resolve_columns(header, columns.TITLE, columns.TITLE_REQUIRED, "D3_building", Path("t.csv"),
                              {"D3_building": {"bld_name": "특이한열"}})
        self.assertEqual(col["bld_name"], 3)

    def test_headerless_file_hint_and_override(self):
        f = self.tmp / "mart_djy_03.txt"
        f.write_text("11200-100000001|서울특별시 성동구 성수동1가 1번지|제2종근린생활시설\n"
                     "11200-100000002|서울특별시 성동구 성수동1가 2번지|단독주택\n", encoding="cp949")
        header, _ = open_table(f, {})
        with self.assertRaises(StepError) as cm:
            resolve_columns(header, columns.TITLE, columns.TITLE_REQUIRED, "D3_building", f, {})
        self.assertIn('"headers"', str(cm.exception))
        over = {"headers": {"mart_djy_03.txt": "관리_건축물대장_PK|대지_위치|주_용도_코드_명"}}
        header, rows = open_table(f, over)
        col = resolve_columns(header, columns.TITLE, columns.TITLE_REQUIRED, "D3_building", f, over)
        data = list(rows)
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0][col["main_purps"]], "제2종근린생활시설")

    def test_reference_dictionary_skips_abolished_and_gu_rows(self):
        raw = self.tmp / "raw"
        (raw / "ref").mkdir(parents=True)
        (raw / "ref" / "code.txt").write_text(
            "법정동코드\t법정동명\t폐지여부\n1120011400\t서울특별시 성동구 성수동1가\t존재\n"
            "1120000000\t서울특별시 성동구\t존재\n1120099900\t서울특별시 성동구 옛동\t폐지\n2611010100\t부산광역시 중구 영주동\t존재\n",
            encoding="cp949")
        ctx = Ctx(raw=raw, work=self.tmp / "w", quiet=True)
        self.assertEqual(bjdong.load_reference(ctx, ["11200"]), [("1120011400", "성수동1가")])


if __name__ == "__main__":
    unittest.main()
