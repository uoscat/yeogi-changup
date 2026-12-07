"""실데이터 빌드 실행기.

    python -m pipeline.run --init               # raw/ 폴더와 입력 양식(datasets.csv 등)만 만들기
    python -m pipeline.run --inspect            # raw/ 파일의 인코딩·헤더·첫 줄·자동 열 연결 점검표(work/reports/inspect.txt)
    python -m pipeline.run                      # 00~11 전체(REAL: 규칙 원문 대조일이 모두 있어야 함)
    python -m pipeline.run --draft              # 원문 대조 전 규칙으로 시험 빌드(보고서에 '시험용' 배너)
    python -m pipeline.run --from 05 --to 08    # 일부 단계만(작업 DB work/build.sqlite가 있어야 함)
    python -m pipeline.run --repro              # 전체를 두 번 빌드해 지문이 같은지 확인
    python -m pipeline.07_gates --template      # 출입문 입력 양식 만들기(06까지 끝난 뒤)

자주 쓰는 선택값: --crs-d1 5174(용도지역 .prj가 없을 때) · --crs-d4 · --crs-d2 · --backend shapely|pure
· --raw DIR · --work DIR · --out FILE
"""
from __future__ import annotations

import argparse
import importlib
import shutil
import sqlite3
import sys
import tempfile
import time
import traceback
from pathlib import Path

from . import config
from .util import Ctx, StepError, safe_console

STEPS = (
    ("00", "00_scope", "범위·작업 DB"),
    ("01", "01_fetch", "원천 파일 등록"),
    ("02", "02_parcels", "필지"),
    ("03", "03_buildings", "건축물대장"),
    ("04", "04_address", "주소 사전"),
    ("05", "05_zoning", "용도지역·지구단위계획"),
    ("06", "06_schools", "학교·유치원"),
    ("07", "07_gates", "출입문"),
    ("08", "08_distances", "학교 거리"),
    ("09", "09_rules", "판정 규칙"),
    ("10", "10_validate", "검증·시나리오 주소"),
    ("11", "11_package", "패키징·시나리오 확인"),
)


def step_module(step_id: str):
    for sid, mod, _ in STEPS:
        if sid == step_id:
            return importlib.import_module(f"pipeline.{mod}")
    raise StepError(f"알 수 없는 단계: {step_id}")


def run_steps(ctx: Ctx, start: str = "00", end: str = "11") -> None:
    ids = [s[0] for s in STEPS]
    if start not in ids or end not in ids or ids.index(start) > ids.index(end):
        raise StepError(f"단계 범위가 잘못됐어요: --from {start} --to {end}")
    for sid, mod, label in STEPS[ids.index(start): ids.index(end) + 1]:
        ctx.say(f"[{sid}] {label}")
        t0 = time.perf_counter()
        importlib.import_module(f"pipeline.{mod}").run(ctx)
        ctx.say(f"     … {time.perf_counter() - t0:.1f}s")


def fingerprint(path: Path) -> str | None:
    if not path.exists():
        return None
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM build_info WHERE key = 'data_fingerprint'").fetchone()
        return row[0] if row else None
    finally:
        con.close()


def _parser(prog: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description="여기 창업해도 될까? 실데이터 DB 빌드")
    p.add_argument("--raw", type=Path, default=config.RAW_DIR)
    p.add_argument("--work", type=Path, default=config.WORK_DIR)
    p.add_argument("--out", type=Path, default=config.OUT_DB)
    p.add_argument("--rules", type=Path, default=config.RULES_DIR)
    p.add_argument("--scenario-out", type=Path, default=config.SCENARIO_DIR / "scenarios_real.json")
    p.add_argument("--draft", action="store_true", help="원문 대조 전 규칙 허용(DB를 DRAFT로 표시)")
    p.add_argument("--backend", choices=("auto", "shapely", "pure"), default="auto")
    p.add_argument("--crs-d1", default=None, help="용도지역 파일 좌표계(EPSG 번호), .prj가 없을 때")
    p.add_argument("--crs-d2", default=None)
    p.add_argument("--crs-d4", default=None)
    p.add_argument("--quiet", action="store_true")
    return p


def _ctx(args: argparse.Namespace) -> Ctx:
    return Ctx(raw=args.raw, work=args.work, out=args.out, rules=args.rules, draft=args.draft,
               backend_name=args.backend, quiet=args.quiet, scenario_out=args.scenario_out,
               options={"d1_crs": args.crs_d1, "d2_crs": args.crs_d2, "d4_crs": args.crs_d4,
                        "template": getattr(args, "template", False)})


def _guard(fn) -> int:
    try:
        fn()
        return 0
    except StepError as exc:
        print(f"\n[멈춤] {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n[중단]", file=sys.stderr)
        return 130
    except Exception:  # noqa: BLE001 - 예상 못 한 오류는 전체 내용을 보여 준다
        traceback.print_exc()
        print("\n[오류] 위 내용을 그대로 복사해 물어보면 원인을 찾기 쉬워요.", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    safe_console()
    p = _parser("python -m pipeline.run")
    p.add_argument("--init", action="store_true", help="raw/ 폴더와 입력 양식만 만들기")
    p.add_argument("--inspect", action="store_true", help="raw/ 파일 점검표 만들기")
    p.add_argument("--from", dest="start", default="00")
    p.add_argument("--to", dest="end", default="11")
    p.add_argument("--repro", action="store_true", help="두 번 빌드해 지문 비교")
    args = p.parse_args(argv)
    ctx = _ctx(args)

    if args.init:
        def init() -> None:
            made = importlib.import_module("pipeline.00_scope").init_raw(ctx)
            print("raw/ 준비 완료" + ("" if made else "(이미 있음)"))
            for m in made:
                print(f"  {m}")
        return _guard(init)
    if args.inspect:
        from .inspect_raw import inspect

        return _guard(lambda: print(f"점검표: {inspect(ctx)}"))
    if args.repro:
        return _guard(lambda: repro(ctx))
    return _guard(lambda: (run_steps(ctx, args.start, args.end), _done(ctx) if args.end == "11" else None))


def _done(ctx: Ctx) -> None:
    ctx.say("")
    ctx.say(f"완료: {ctx.out}")
    ctx.say(f"  점검 보고서: {ctx.reports / 'build_report.md'}")
    ctx.say(f"  시나리오 검토표: {ctx.reports / 'scenarios_real_review.md'}")
    ctx.say(f"  10회 반복 확인: STARTUP_CHECK_DB={ctx.out} python scripts/run_scenarios.py --file {ctx.scenario_out} --repeat 10")


def repro(ctx: Ctx) -> None:
    """같은 원천으로 두 번 빌드(두 번째는 임시 폴더)해 data_fingerprint가 같은지 본다."""
    run_steps(ctx)
    first = fingerprint(ctx.out)
    with tempfile.TemporaryDirectory() as td:
        other = Ctx(raw=ctx.raw, work=Path(td) / "work", out=Path(td) / "again.sqlite", rules=ctx.rules, draft=ctx.draft,
                    backend_name=ctx.backend_name, quiet=True, options=ctx.options, scenario_out=Path(td) / "s.json")
        ctx.say("[repro] 같은 원천으로 한 번 더 빌드하는 중…")
        run_steps(other)
        second = fingerprint(other.out)
        shutil.rmtree(Path(td) / "work", ignore_errors=True)
    same = first is not None and first == second
    ctx.say(f"[repro] 지문 1회차 {str(first)[:16]} / 2회차 {str(second)[:16]} → {'동일' if same else '다름'}")
    if not same:
        raise StepError("두 번 빌드한 DB의 지문이 달라요. 공간 라이브러리 버전·원천 파일이 바뀌지 않았는지 확인하세요.")


def main_single(step_id: str, argv: list[str] | None = None) -> None:
    """python -m pipeline.05_zoning 처럼 단계 하나만 실행."""
    safe_console()
    p = _parser(f"python -m pipeline.{step_module(step_id).__name__.split('.')[-1]}")
    if step_id == "07":
        p.add_argument("--template", action="store_true", help="출입문 입력 양식 만들기")
    args = p.parse_args(argv)
    ctx = _ctx(args)
    code = _guard(lambda: run_steps(ctx, step_id, step_id))
    raise SystemExit(code)


if __name__ == "__main__":
    raise SystemExit(main())
