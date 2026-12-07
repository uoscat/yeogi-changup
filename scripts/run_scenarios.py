"""시나리오 실행·재현성 검증.

    python scripts/run_scenarios.py                    # 전체 시나리오 1회, 기대 판정과 비교
    python scripts/run_scenarios.py --repeat 10        # 새 프로세스 10개(해시 시드 무작위)로 반복해 출력 해시 일치율 확인
    python scripts/run_scenarios.py --via mcp          # MCP 클라이언트(같은 프로세스)로 호출
    python scripts/run_scenarios.py --via http --url http://127.0.0.1:8000/mcp   # 띄워 둔 서버·배포 서버 점검
    python scripts/run_scenarios.py --show T2          # 시나리오 하나의 도구 출력 전체 보기
    python scripts/run_scenarios.py --repeat 10 --md results.md   # 기획서 증빙용 표 저장
    python scripts/run_scenarios.py --file scenarios/scenarios_real.json --via http --url https://<배포 주소>/mcp --repeat 10
                                                       # 실데이터 DB용 시나리오 파일로 배포 서버 점검
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.scenario_runner import SCENARIO_FILE, ScenarioResult, load_scenarios, run_all  # noqa: E402


def _select(args: argparse.Namespace) -> list[dict]:
    scenarios = load_scenarios(args.file)
    if args.group != "all":
        scenarios = [s for s in scenarios if s["group"] == args.group]
    if args.only:
        wanted = {x.strip() for x in args.only.split(",")}
        scenarios = [s for s in scenarios if s["id"] in wanted]
    return scenarios


def _child_hashes(args: argparse.Namespace, seed: int) -> dict[str, str]:
    cmd = [sys.executable, str(Path(__file__).resolve()), "--emit-hashes", "--via", args.via, "--group", args.group,
           "--file", str(args.file)]
    if args.only:
        cmd += ["--only", args.only]
    if args.url:
        cmd += ["--url", args.url]
    env = {**os.environ, "PYTHONHASHSEED": str(seed)}
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, cwd=ROOT, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def _table(results: list[ScenarioResult], repeat: dict[str, str] | None) -> list[str]:
    head = "| ID | 기능 | 시나리오 | 기대 | 결과 | 일치 |" + (" 반복 일치 |" if repeat else "") + " 출력 해시 |"
    sep = "| --- | --- | --- | --- | --- | --- |" + (" --- |" if repeat else "") + " --- |"
    lines = [head, sep]
    for r in results:
        row = f"| {r.id} | {r.feature} | {r.title} | {r.expected} | {r.actual} | {'O' if r.ok else 'X'} |"
        if repeat:
            row += f" {repeat[r.id]} |"
        lines.append(row + f" `{r.digest}` |")
    return lines


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python scripts/run_scenarios.py")
    p.add_argument("--file", type=Path, default=SCENARIO_FILE, help="시나리오 JSON(기본: scenarios/scenarios.json)")
    p.add_argument("--via", choices=("direct", "mcp", "http"), default="direct")
    p.add_argument("--url", default=None)
    p.add_argument("--group", choices=("all", "main", "extra"), default="all")
    p.add_argument("--only", default="")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--md", type=Path, default=None)
    p.add_argument("--show", default="")
    p.add_argument("--emit-hashes", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    scenarios = _select(args)
    results = run_all(args.via, scenarios, args.url)

    if args.emit_hashes:
        print(json.dumps({r.id: r.digest for r in results}))
        return 0
    if args.show:
        for r in results:
            if r.id == args.show:
                for out in r.outputs:
                    data = json.loads(out)
                    print(json.dumps(data, ensure_ascii=False, indent=2))
                    if data.get("report"):
                        print("\n" + data["report"])
                    print()
        return 0

    repeat_cell: dict[str, str] | None = None
    if args.repeat > 1:
        runs = []
        for seed in range(1, args.repeat + 1):  # 몇 분 걸릴 수 있어 진행 상황을 한 줄씩 보여 준다
            t0 = time.time()
            runs.append(_child_hashes(args, seed))
            print(f"  반복 {seed}/{args.repeat} 끝 ({time.time() - t0:.0f}초, 해시 시드 {seed})", flush=True)
        repeat_cell = {}
        for r in results:
            same = sum(1 for run in runs if run.get(r.id) == r.digest)
            repeat_cell[r.id] = f"{same}/{args.repeat}"

    lines = _table(results, repeat_cell)
    print("\n".join(lines))
    failed = [r for r in results if not r.ok]
    for r in failed:
        print(f"\n[X] {r.id} {r.title}")
        for prob in r.problems:
            print(f"    - {prob}")
    mismatched = [k for k, v in (repeat_cell or {}).items() if not v.startswith(f"{args.repeat}/")]
    summary = f"\n시나리오 {len(results)}개 중 기대 일치 {len(results) - len(failed)}개 (경로: {args.via})"
    if repeat_cell is not None:
        summary += f", {args.repeat}회 반복 해시 일치 {len(results) - len(mismatched)}/{len(results)}"
    print(summary)
    if args.md:
        args.md.write_text("\n".join(lines) + "\n" + summary.strip() + "\n", encoding="utf-8")
        print(f"표 저장: {args.md}")
    return 0 if not failed and not mismatched else 1


if __name__ == "__main__":
    raise SystemExit(main())
