"""시나리오 실행기: scenarios/scenarios.json의 도구 호출을 순서대로 실행하고 기대값과 비교한다.

호출 경로는 세 가지다.
- direct: 판정 코어 함수를 바로 부른다(가장 빠름).
- mcp:    MCP 클라이언트로 같은 프로세스 안의 서버에 붙는다(도구 등록·직렬화까지 확인).
- http:   MCP 클라이언트로 Streamable HTTP 엔드포인트에 붙는다(배포 서버 점검용).
세 경로의 출력은 같은 JSON 문자열이어야 하고, 시나리오 해시도 같아야 한다.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

ROOT = Path(__file__).resolve().parents[1]
SCENARIO_FILE = ROOT / "scenarios" / "scenarios.json"
F1 = "resolve_address_and_business"

AsyncCaller = Callable[[str, dict[str, Any]], Awaitable[str]]


def load_scenarios(path: Path = SCENARIO_FILE) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["scenarios"]


@dataclass
class ScenarioResult:
    id: str
    group: str
    feature: str
    title: str
    expected: str
    actual: str
    outputs: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def digest(self) -> str:
        return hashlib.sha256("\n".join(self.outputs).encode("utf-8")).hexdigest()[:16]


def _label(d: dict[str, Any]) -> str:
    if d.get("verdict"):
        return f"{d['status']}/{d['verdict']}"
    return str(d.get("status"))


def _check(expect: dict[str, Any], data: dict[str, Any], reports: dict[str, str]) -> list[str]:
    problems: list[str] = []
    for key in ("status", "verdict"):
        if key in expect and data.get(key) != expect[key]:
            problems.append(f"{key}: 기대 {expect[key]} / 실제 {data.get(key)}")
    if "candidates_first" in expect:
        cands = data.get("candidates") or []
        if not cands or cands[0] != expect["candidates_first"]:
            problems.append(f"candidates[0]: 기대 {expect['candidates_first']} / 실제 {cands[:1]}")
    if "missing" in expect and data.get("missing") != expect["missing"]:
        problems.append(f"missing: 기대 {expect['missing']} / 실제 {data.get('missing')}")
    for text in expect.get("report_contains", []):
        if text not in (data.get("report") or ""):
            problems.append(f"report에 '{text}' 없음")
    for text in expect.get("summary_contains", []):
        if text not in (data.get("summary") or ""):
            problems.append(f"summary에 '{text}' 없음")
    if "same_report_as" in expect:
        other = reports.get(expect["same_report_as"])
        if other is None or other != data.get("report"):
            problems.append(f"report가 {expect['same_report_as']}와 다름")
    if "site_id_suffix" in expect and not str(data.get("site_id", "")).endswith(expect["site_id_suffix"]):
        problems.append(f"site_id: '{expect['site_id_suffix']}'로 끝나야 함 / 실제 {data.get('site_id')}")
    return problems


async def run_all_async(call: AsyncCaller, scenarios: list[dict[str, Any]]) -> list[ScenarioResult]:
    results: list[ScenarioResult] = []
    reports: dict[str, str] = {}
    for sc in scenarios:
        last_expect = sc["calls"][-1]["expect"]
        expected = f"{last_expect['status']}/{last_expect['verdict']}" if "verdict" in last_expect else last_expect["status"]
        res = ScenarioResult(sc["id"], sc["group"], sc["feature"], sc["title"], expected, "")
        site_id: str | None = None
        data: dict[str, Any] = {}
        for i, c in enumerate(sc["calls"], 1):
            args = {k: (site_id if v == "$site_id" else v) for k, v in c["args"].items()}
            if any(v is None for v in args.values()):
                res.problems.append(f"호출 {i}: site_id 없음(앞 단계 실패)")
                break
            out = await call(c["tool"], args)
            res.outputs.append(out)
            data = json.loads(out)
            if c["tool"] == F1 and data.get("status") == "OK":
                site_id = data["site_id"]
            res.problems.extend(f"호출 {i} {c['tool']}: {p}" for p in _check(c["expect"], data, reports))
        res.actual = _label(data)
        if data.get("report"):
            reports[sc["id"]] = data["report"]
        results.append(res)
    return results


def direct_caller() -> AsyncCaller:
    from startup_check import core

    fns = {
        core.TOOL_F1: core.resolve_address_and_business,
        core.TOOL_F2: core.check_zoning_and_building,
        core.TOOL_F3: core.check_school_protection_zone,
        core.TOOL_F4: core.generate_startup_diagnosis_report,
    }

    async def call(tool: str, args: dict[str, Any]) -> str:
        return core.to_json(fns[tool](**args))

    return call


async def _via_client(target: Any, scenarios: list[dict[str, Any]]) -> list[ScenarioResult]:
    from mcp import Client

    async with Client(target) as client:
        async def call(tool: str, args: dict[str, Any]) -> str:
            res = await client.call_tool(tool, args)
            texts = [c.text for c in res.content if getattr(c, "type", None) == "text"]
            is_error = getattr(res, "is_error", None) or getattr(res, "isError", False)  # mcp 2.x / 1.x
            if is_error or len(texts) != 1:
                raise RuntimeError(f"{tool} 호출 실패: {res}")
            return texts[0]

        return await run_all_async(call, scenarios)


def run_all(via: str = "direct", scenarios: list[dict[str, Any]] | None = None, url: str | None = None) -> list[ScenarioResult]:
    scenarios = scenarios if scenarios is not None else load_scenarios()
    if via == "direct":
        return asyncio.run(run_all_async(direct_caller(), scenarios))
    if via == "mcp":
        from startup_check.server import build_server

        return asyncio.run(_via_client(build_server(), scenarios))
    if via == "http":
        if not url:
            raise ValueError("--via http에는 --url이 필요합니다")
        return asyncio.run(_via_client(url, scenarios))
    raise ValueError(f"알 수 없는 경로: {via}")
