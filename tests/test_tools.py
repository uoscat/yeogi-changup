"""도구 4개 판정 테스트: 시나리오 전체, 경계값, 출력 형식, 환각 제어."""
import json
import unittest

from scripts.scenario_runner import load_scenarios, run_all
from startup_check import config, core, db


def f1(*args, **kwargs):
    return core.resolve_address_and_business(*args, **kwargs)


class ScenarioTest(unittest.TestCase):
    def test_all_scenarios_match_expectations(self):
        results = run_all("direct")
        self.assertEqual(len(results), len(load_scenarios()))
        for r in results:
            with self.subTest(scenario=r.id):
                self.assertTrue(r.ok, "\n".join(r.problems))

    def test_main_scenarios_cover_four_verdicts(self):
        verdicts = {r.actual.split("/")[-1] for r in run_all("direct") if r.group == "main"}
        self.assertTrue({"가능", "조건부", "불가", "보류"} <= verdicts)


class BoundaryTest(unittest.TestCase):
    """교육환경법 제8조 '50미터까지'·'200미터까지' → 같은 값 포함."""

    def school(self, road_no: int) -> dict:
        sid = f1(f"동대문구 샘플학교길 {road_no}", "PC방", "1층" if road_no > 9 else "2층", "70㎡")["site_id"]
        return core.check_school_protection_zone(sid)

    def test_gate_49_vs_51(self):
        t5, t6 = self.school(5), self.school(9)
        self.assertEqual((t5["verdict"], t5["decisive"]["d_gate"]), ("불가", 49.0))
        self.assertEqual((t6["verdict"], t6["decisive"]["d_gate"]), ("조건부", 51.0))

    def test_inclusive_thresholds(self):
        self.assertEqual(self.school(11)["verdict"], "불가")    # 출입문 50.00m
        self.assertEqual(self.school(13)["verdict"], "조건부")  # 경계 200.00m
        self.assertEqual(self.school(15)["verdict"], "가능")    # 경계 200.50m

    def test_near_threshold_shows_two_decimals(self):
        self.assertEqual(core.fmt_m(49.0), "49.00m")
        self.assertEqual(core.fmt_m(50.04), "50.04m")
        self.assertEqual(core.fmt_m(200.5), "200.50m")
        self.assertEqual(core.fmt_m(120.0), "120.0m")
        self.assertEqual(core.fmt_m(171.17), "171.2m")

    def test_exempt_schools_do_not_count(self):
        out = core.check_school_protection_zone(f1("동대문구 샘플로 20", "노래방", "2층", "50㎡")["site_id"])
        kinder = [s for s in out["schools"] if s["level"] == "유치원"][0]
        self.assertTrue(kinder["exempt"])
        self.assertEqual(out["decisive"]["level"], "초등학교")

    def test_unregulated_business_is_never_blocked(self):
        sid = f1("동대문구 샘플학교길 5", "편의점", "1층", "80㎡")["site_id"]   # 정문 49m
        out = core.check_school_protection_zone(sid)
        self.assertEqual(out["verdict"], "가능")
        self.assertTrue(any("제9조제18호" in c for c in out["conditions"]))  # 담배자동판매기 안내만


class OutputFormatTest(unittest.TestCase):
    def test_reports_fit_limit_and_fixed_lines(self):
        for r in run_all("direct"):
            for out in r.outputs:
                data = json.loads(out)
                if "report" not in data:
                    continue
                with self.subTest(scenario=r.id):
                    report = data["report"]
                    self.assertLessEqual(len(report), config.MAX_REPORT_CHARS)
                    self.assertIn("[종합 판정] " + config.VERDICT_LABEL[data["verdict"]], report)
                    self.assertIn("| 항목 | 결과 | 근거 |", report)
                    self.assertIn("데이터 기준일:", report)
                    self.assertTrue(report.endswith("최종 확인은 구청과 교육지원청에서 하세요."))

    def test_json_is_compact_with_fingerprint(self):
        out = core.to_json(f1("광진구 광진샘플로 10", "카페", "1층", "85㎡"))
        self.assertNotIn(", ", out[:40])
        data = json.loads(out)
        self.assertEqual(list(data)[0], "tool")
        self.assertEqual(len(data["fp"]), 12)
        self.assertEqual(data["data"], {"db": "v1.0-sample", "mode": "SAMPLE"})

    def test_site_id_round_trip(self):
        sid = f1("광진샘플로 10 1층 카페 15평", "")["site_id"]
        self.assertEqual(sid, "v2|bbcbfjjjaabaabaaaaa|bbcbf-Saaab|F1|CAFE|49.59")
        with db.session() as con:
            site = core.load_site(con, sid)
        self.assertEqual((site.floor.label, site.area_m2, site.biz.code), ("1층", 49.59, "CAFE"))


class HallucinationGuardTest(unittest.TestCase):
    def test_invalid_site_ids(self):
        for bad in ["", "abc", "v2|bbcdajjjaabaacaaaaa|bbcda-Saaab|F2|KARAOKE",          # 칸 부족
                    "v2|jjjjjjjjjjjjjjjjjjj|-|F1|CAFE|NA",                             # 없는 필지
                    "v2|bbcdajjjaabaacaaaaa|bbcbf-Saaab|F2|KARAOKE|50.00",             # 다른 필지의 건물
                    "v2|bbcdajjjaabaacaaaaa|bbcda-Saaab|F2|SAUNA|50.00",               # 없는 업종
                    "v1|1123099900100200000|11230-S0001|F2|KARAOKE|50.00"]:            # 옛 형식(숫자 그대로)
            with self.subTest(site_id=bad):
                for fn in (core.check_zoning_and_building, core.check_school_protection_zone,
                           core.generate_startup_diagnosis_report):
                    self.assertEqual(fn(bad)["status"], "INVALID_SITE_ID")

    def test_site_id_tolerates_quotes(self):
        sid = f1("광진구 광진샘플로 10", "카페", "1층", "85㎡")["site_id"]
        self.assertEqual(core.check_zoning_and_building(f'"{sid}"')["status"], "OK")

    def test_need_info_lists_every_missing_field(self):
        out = f1("광진구 광진샘플로 10")
        self.assertEqual((out["status"], out["missing"]), ("NEED_INFO", ["business", "floor"]))
        self.assertEqual(f1("", "카페")["missing"], ["address", "floor"])

    def test_single_floor_building_needs_no_floor(self):
        out = f1("동대문구 샘플로 40", "PC방", None, "70㎡")
        self.assertEqual(out["status"], "OK")
        self.assertIn("건물이 한 개 층뿐이라 그 층으로 진단해요", out["notes"])

    def test_unknown_floor_is_conditional_not_guessed(self):
        out = f1("광진구 광진샘플로 10", "카페", "모름", "85㎡")
        self.assertTrue(out["site_id"].endswith("|NA|CAFE|85.00"))
        f2 = core.check_zoning_and_building(out["site_id"])
        self.assertEqual((f2["verdict"], f2["building"]["result"].startswith("입점 층 미정")), ("조건부", True))

    def test_wrong_gu_suggests_the_right_one(self):
        out = f1("동대문구 성수샘플길 15", "카페", "1층")
        self.assertEqual((out["status"], out["candidates"]), ("CANDIDATES", ["서울 성동구 성수샘플길 15"]))

    def test_prompt_refusal_matches_server_refusal(self):
        """모델이 도구를 안 불러도(프롬프트), 잘못 불러도(서버) 거절 문구가 같아야 한다."""
        from pathlib import Path

        prompt = (Path(__file__).resolve().parents[1] / "AGENT_PROMPT.md").read_text(encoding="utf-8")
        refusal = f1("오늘 서울 날씨 어때?")["message"]
        self.assertIn(refusal, prompt)

    def test_large_cafe_switches_to_class_two(self):
        f2 = core.check_zoning_and_building(f1("광진구 광진샘플로 10", "카페", "1층", "300㎡")["site_id"])
        self.assertEqual(f2["building"]["required"], "제2종 근린생활시설")     # 300㎡ 이상은 2종
        self.assertEqual(f2["verdict"], "조건부")


if __name__ == "__main__":
    unittest.main()


class SeoulOrdinanceRuleTest(unittest.TestCase):
    """서울시 도시계획 조례(2026.7.13.): 2종일반의 PC방·노래연습장은 12m 도로 조건, 업종 행이 '*' 행보다 먼저."""

    def zoning(self, biz: str) -> dict:
        sid = f1("광진구 광진샘플로 10", biz, "1층", "70㎡")["site_id"]  # 샘플: 제2종일반주거지역
        return core.check_zoning_and_building(sid)

    def test_pc_and_karaoke_need_12m_road_in_class2_residential(self):
        for biz in ("PC방", "코인노래방"):
            out = self.zoning(biz)
            self.assertEqual(out["zoning"]["verdict"], "조건부", biz)
            self.assertIn("별표5", out["zoning"]["basis"])
            self.assertTrue(out["conditions"][0].startswith("너비 12m 이상 도로에 접한 대지인지 확인 필요"))

    def test_restaurant_keeps_general_rule(self):
        out = self.zoning("한식당")
        self.assertEqual(out["zoning"]["verdict"], "가능")

    def test_short_headline_in_report(self):
        sid = f1("광진구 광진샘플로 10", "PC방", "1층", "70㎡")["site_id"]
        report = core.generate_startup_diagnosis_report(sid)["report"]
        first = report.splitlines()[0] if not report.startswith("※") else report.splitlines()[1]
        self.assertIn("너비 12m 이상 도로에 접한 대지인지 확인 필요", first)
        self.assertNotIn("지적도", first)

