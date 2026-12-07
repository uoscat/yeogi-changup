"""11 패키징: 작업 DB에서 서비스용 표만 새 파일로 옮겨 startup_check_v1.sqlite를 만들고, 실데이터 시나리오를 만들어 돌려 본다.

- 내용 기준 지문(data_fingerprint)을 build_info에 남긴다. 같은 원천·같은 규칙이면 몇 번을 빌드해도 같은 값이다.
- 외래키를 검사하고, 임시 파일에 다 만든 뒤 한 번에 바꿔 끼운다(실패해도 기존 DB는 그대로).
- 10_validate가 고른 주소로 scenarios_real.json을 쓰고, 이 DB로 두 번 돌려 기대값·출력이 같은지 확인한다.
"""
from __future__ import annotations

import json
import os
import sqlite3
from importlib import metadata

from builder.common import DATA_TABLES, RULE_TABLES, table_fingerprint

from . import config, scenarios
from .util import Ctx, StepError, connect, get_metric

SCHEMA_VERSION = "1"


def _libs(backend_name: str) -> str:
    if backend_name != "shapely":
        return backend_name
    parts = []
    for pkg in ("shapely", "pyproj", "geopandas", "pyogrio"):
        try:
            parts.append(f"{pkg} {metadata.version(pkg)}")
        except metadata.PackageNotFoundError:
            pass
    return ", ".join(parts)


def package(ctx: Ctx) -> dict[str, str]:
    stage = connect(ctx)
    picks = get_metric(stage, "scenario_picks", {})
    rules = get_metric(stage, "rules", {})
    stage.close()
    out = ctx.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".tmp.sqlite")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        con.executescript(config.SCHEMA.read_text(encoding="utf-8"))
        con.execute("ATTACH DATABASE ? AS stg", (str(ctx.stage_db.resolve()),))
        with con:
            for t in DATA_TABLES + RULE_TABLES:
                cols = [r[1] for r in con.execute(f"PRAGMA main.table_info({t})")]
                order = ", ".join(f'"{c}"' for c in cols)
                con.execute(f'INSERT INTO main."{t}" ({order}) SELECT {order} FROM stg."{t}" ORDER BY {order}')
        con.execute("DETACH DATABASE stg")
        fk = con.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            raise StepError(f"외래키 위반 {len(fk)}건: {[tuple(x) for x in fk[:5]]}")
        mode = "DRAFT" if ctx.draft else "REAL"
        info = {
            "db_version": config.DB_VERSION,
            "data_mode": mode,
            "schema_version": SCHEMA_VERSION,
            "data_fingerprint": table_fingerprint(con, DATA_TABLES + RULE_TABLES),
            "rules_fingerprint": table_fingerprint(con, RULE_TABLES),
            "rules_unverified": str(rules.get("unverified", 0)),
            "builder": f"pipeline ({_libs(ctx.backend.name)})",
        }
        with con:
            con.executemany("INSERT INTO build_info VALUES (?,?)", sorted(info.items()))
        con.execute("VACUUM")
        con.close()
        os.replace(tmp, out)
    except BaseException:
        con.close()
        tmp.unlink(missing_ok=True)
        raise
    ctx.say(f"  DB: {out} ({out.stat().st_size / 1e6:.1f} MB) · {info['data_mode']} · 지문 {info['data_fingerprint'][:16]}")

    if picks:
        write_scenarios(ctx, picks, info)
    return info


def write_scenarios(ctx: Ctx, picks: dict, info: dict[str, str]) -> None:
    from scripts.scenario_runner import run_all

    doc, review = scenarios.build(picks, ctx.out, f"{info['db_version']}-{info['data_mode'].lower()}")
    with scenarios.runtime_db(ctx.out):
        first = run_all("direct", doc["scenarios"])
        second = run_all("direct", doc["scenarios"])
    bad = [f"{r.id}: {r.problems}" for r in first if not r.ok]
    if bad:
        raise StepError("실데이터 시나리오가 기대값과 달라요:\n- " + "\n- ".join(bad))
    if [r.digest for r in first] != [r.digest for r in second]:
        raise StepError("같은 시나리오를 두 번 돌렸는데 출력이 달라요(결정론 깨짐).")
    ctx.scenario_out.parent.mkdir(parents=True, exist_ok=True)
    ctx.scenario_out.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (ctx.reports / "scenarios_real_review.md").write_text(scenarios.review_markdown(review, info), encoding="utf-8")
    ids = ", ".join(s["id"] for s in doc["scenarios"])
    ctx.say(f"  시나리오 {len(doc['scenarios'])}개({ids}) → {ctx.scenario_out} · 두 번 실행 출력 일치")
    ctx.say("  시연 전 확인: reports/scenarios_real_review.md")


def run(ctx: Ctx) -> None:
    package(ctx)


if __name__ == "__main__":
    from .run import main_single

    main_single("11")
