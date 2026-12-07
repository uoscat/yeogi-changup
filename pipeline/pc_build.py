"""개발 PC에서 실데이터 DB를 한 번에 만드는 실행기(run_build.bat이 부른다).

    python -m pipeline.pc_build                 # 설치 → 자가 점검 → 다운로드 정리 → 점검표 → 시험(DRAFT) 빌드
    python -m pipeline.pc_build --skip-install  # 패키지가 이미 있으면
    python -m pipeline.pc_build --src D:\\받은파일  # 다운로드 폴더가 다르면

화면에 보이는 내용을 work/pc_build_log.txt에도 그대로 남긴다. 문제가 생기면 이 파일 하나만 보면 된다.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "work" / "pc_build_log.txt"
IMPORT_CHECK = ("import geopandas, shapely, pyproj, pyogrio, numpy; "
                "print('geopandas', geopandas.__version__, '| shapely', shapely.__version__, '| pyproj', pyproj.__version__, "
                "'| PROJ', pyproj.proj_version_str, '| pyogrio', pyogrio.__version__, '| GDAL', pyogrio.__gdal_version_string__)")


def rules_all_verified() -> bool:
    """판정 규칙표의 모든 행에 원문 대조일이 있으면 실데이터(REAL) 빌드, 아니면 시험(DRAFT) 빌드."""
    path = ROOT / "data" / "rules" / "zoning_rule.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        return all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", (r.get("verified_at") or "").strip()) for r in csv.DictReader(f))


class Tee:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.replace(path.with_name("pc_build_log.prev.txt"))
        self.f = path.open("w", encoding="utf-8")

    def __call__(self, text: str = "") -> None:
        try:
            print(text, flush=True)
        except UnicodeEncodeError:
            print(text.encode("ascii", "replace").decode(), flush=True)
        self.f.write(text + "\n")
        self.f.flush()

    def raw(self, line: str) -> None:
        try:
            sys.stdout.write(line)
            sys.stdout.flush()
        except UnicodeEncodeError:
            sys.stdout.write(line.encode("ascii", "replace").decode())
        self.f.write(line)
        self.f.flush()


def step(log: Tee, title: str, cmd: list[str]) -> int:
    log("")
    log(f"=== {title}")
    log("$ " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    t0 = time.time()
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                text=True, encoding="utf-8", errors="replace", bufsize=1)
    except OSError as exc:
        log(f"--- 실행하지 못함: {exc}")
        return 127
    assert proc.stdout is not None
    for line in proc.stdout:
        log.raw(line)
    rc = proc.wait()
    log(f"--- 종료 코드 {rc} · {time.time() - t0:.0f}초")
    return rc


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline.pc_build")
    p.add_argument("--src", type=Path, default=Path.home() / "Downloads", help="포털에서 받은 파일이 있는 폴더")
    p.add_argument("--skip-install", action="store_true")
    p.add_argument("--skip-selftest", action="store_true")
    p.add_argument("--no-build", action="store_true", help="정리·점검표까지만")
    p.add_argument("--draft", action="store_true", help="규칙 대조가 끝났어도 시험(DRAFT)으로 빌드")
    a = p.parse_args(argv)

    log = Tee(LOG)
    py = sys.executable
    log(f"여기 창업해도 될까? — 실데이터 빌드 ({dt.datetime.now():%Y-%m-%d %H:%M})")
    log(f"Python {platform.python_version()} ({py}) · {platform.platform()}")
    log(f"프로젝트 {ROOT}")
    log(f"원천 폴더 {a.src}")
    results: dict[str, int] = {}

    if sys.version_info < (3, 10):
        log("Python 3.10 이상이 필요해요. python.org에서 3.11을 설치한 뒤 다시 실행하세요.")
        return 1
    if not a.skip_install:
        rc = step(log, "1. 빌드용 패키지 설치(geopandas·shapely·pyproj·pyogrio)",
                  [py, "-m", "pip", "install", "--disable-pip-version-check", "-r", "requirements-build.txt"])
        results["설치"] = rc
        if rc != 0:
            log("설치가 안 됐어요. 인터넷 연결(학교·회사 망이면 프록시)을 확인한 뒤 다시 실행하세요.")
            return finish(log, results)
    rc = step(log, "2. 설치 확인", [py, "-c", IMPORT_CHECK])
    results["설치 확인"] = rc
    if rc != 0:
        return finish(log, results)
    if not a.skip_selftest:
        results["자가 점검"] = step(log, "3. 자가 점검(실빌드와 같은 공간 연산으로 샘플을 다시 만들어 비교)",
                                    [py, "-m", "pipeline.selftest", "--backend", "shapely"])
    rc = step(log, "4. 다운로드 폴더 → raw/ 정리", [py, "-m", "pipeline.organize", "--src", str(a.src)])
    results["정리"] = rc
    results["점검표"] = step(log, "5. 원천 파일 점검표(work/reports/inspect.txt)", [py, "-m", "pipeline.run", "--inspect"])
    if rc == 2:
        log("필수 원천 파일이 아직 없어 빌드는 건너뛰어요. 위 '못 찾음' 줄을 보고 받은 뒤 다시 실행하세요.")
        return finish(log, results)
    if rc != 0 or a.no_build:
        return finish(log, results)
    real = rules_all_verified() and not a.draft
    label = "실데이터 빌드" if real else "시험 빌드"
    results[label] = step(log, f"6. {'실데이터(REAL)' if real else '시험(DRAFT)'} 빌드: 00~11 단계",
                          [py, "-m", "pipeline.run"] + ([] if real else ["--draft"]))
    if results[label] == 0 and (ROOT / "scenarios" / "scenarios_real.json").exists():
        os.environ["STARTUP_CHECK_DB"] = str(ROOT / "data" / "startup_check_v1.sqlite")
        results["10회 반복"] = step(log, "7. 실데이터 시나리오 10회 반복(같은 입력 → 같은 출력)",
                                  [py, "scripts/run_scenarios.py", "--file", "scenarios/scenarios_real.json", "--repeat", "10"])
        results["출입문 양식"] = step(log, "8. 학교 출입문 입력 양식(raw/D7_gate/gates_template.csv)",
                                  [py, "-m", "pipeline.07_gates", "--template"])
    return finish(log, results)


def finish(log: Tee, results: dict[str, int]) -> int:
    log("")
    log("=== 결과")
    for k, rc in results.items():
        log(f"  {k}: {'통과' if rc == 0 else f'문제 있음(코드 {rc})'}")
    outputs = [ROOT / "work" / "reports" / "build_report.md", ROOT / "work" / "reports" / "scenarios_real_review.md",
               ROOT / "scenarios" / "scenarios_real.json", ROOT / "data" / "startup_check_v1.sqlite"]
    made = [str(p.relative_to(ROOT)) for p in outputs if p.exists()]
    if made:
        log("  만들어진 것: " + ", ".join(made))
    log(f"  기록: {LOG}")
    log("Claude에게 '빌드 돌렸어'라고 알려 주면 이 기록과 보고서를 읽고 이어서 고칩니다.")
    return 0 if all(rc == 0 for rc in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
