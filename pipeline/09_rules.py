"""09 판정 규칙: data/rules/*.csv(사람이 법령·조례 원문과 대조해 작성)를 적재·검증한다.

- REAL(기본): 모든 용도지역 규칙에 근거 조문과 원문 대조일(YYYY-MM-DD)이 있어야 한다. 없으면 멈춘다.
- DRAFT(--draft): 대조 전 규칙도 넣되, DB를 DRAFT로 표시해 보고서 맨 위에 '시험용' 배너가 붙는다.
"""
from __future__ import annotations

from builder.common import DATE_RE, RULE_TABLES, load_rules, read_csv

from . import config
from .util import Ctx, StepError, connect, set_metric


def run(ctx: Ctx) -> None:
    con = connect(ctx)
    mode = "DRAFT" if ctx.draft else "REAL"
    rules = read_csv(ctx.rules / "zoning_rule.csv")
    bad_zone = sorted({r["zone_name"] for r in rules} - set(config.ZONE_NAMES))
    with con:
        for t in reversed(RULE_TABLES):
            con.execute(f"DELETE FROM {t}")
        problems = load_rules(con, ctx.rules, mode)
        problems += [f"zoning_rule: 용도지역 이름 오타 '{z}'(정식 명칭이어야 조회됨)" for z in bad_zone]
        unverified = sum(1 for r in rules if not DATE_RE.match(r["verified_at"]))
        set_metric(con, "rules", {"mode": mode, "zoning_rules": len(rules), "unverified": unverified})
    con.close()
    if problems:
        hint = ("\n  원문 대조 전 규칙으로 먼저 시험 빌드하려면 --draft를 붙이세요(보고서에 '시험용' 배너가 붙어요)."
                if mode == "REAL" and unverified else "")
        raise StepError("판정 규칙 확인이 필요해요:\n- " + "\n- ".join(problems) + hint)
    ctx.say(f"  규칙 적재({mode}): 용도지역 규칙 {len(rules)}개" + (f", 원문 대조 전 {unverified}개" if unverified else ""))


if __name__ == "__main__":
    from .run import main_single

    main_single("09")
