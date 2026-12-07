"""03 건축물대장: 표제부·층별개요(+지역지구구역) 파일에서 PNU를 만들고, 층별 용도를 use_class로 정규화한다.

- PNU = 시군구 5 + 법정동 5 + 대지구분(대지 1, 산 2) + 본번 4 + 부번 4. 여기서 틀리면 조인이 조용히 비므로
  필지와 맞는 비율(조인율)을 지표로 남기고, 너무 낮으면 멈춘다.
- 코드 열이 없고 이름만 있으면(시군구명·법정동명·대지위치) 법정동 이름 사전(bjdong.py)으로 코드를 찾는다.
- 부속건축물(경비실·창고 등)과 총괄표제부는 빼고 주건축물만 쓴다(같은 주소에 건물이 겹쳐 후보가 늘어나지 않게).
- 매핑표에 없는 용도명은 '기타'로 두고 reports/use_class_other.csv에 모은다.
- 큰 파일(서울 전체 층별개요 수백만 행)도 한 줄씩 읽으며 대상 구만 남긴다.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable

from builder.build_sample_db import classify_use, load_use_map

from . import bjdong
from . import columns as C
from . import config
from .util import (Ctx, StepError, connect, gu_names, in_scope_codes, list_files, load_overrides, norm_header,
                   open_table, resolve_columns, set_metric, write_csv)

TABLE_SUFFIXES = (".csv", ".txt", ".xlsx")
MIN_JOIN_RATE = 0.6
Getter = Callable[[str], str]


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def _int(text: str) -> int | None:
    try:
        return int(float(text)) if text not in ("", None) else None
    except ValueError:
        return None


def plat_gb_candidates(code: str, name: str, plat: bjdong.Plat | None) -> list[str]:
    """PNU 11번째 자리 후보(대지 '1', 산 '2'). 건축물대장은 0=대지·1=산·2=블록이지만 PNU식(1·2)으로 주는 곳도 있어
    애매한 값은 두 해석을 모두 돌려주고, 실제 필지가 있는 쪽을 고른다."""
    code = code.strip()
    if code == "0":
        return ["1"]
    if code == "1":
        return ["2", "1"]
    if code == "2":
        return ["2"]  # 대장식 '블록'이면 필지가 없어 조인되지 않는다
    n = name.strip()
    if n:
        if "산" in n or n.upper() in ("Y", "1"):
            return ["2"]
        if "블" in n:
            return []
        return ["1"]
    if plat is not None:
        return ["2" if plat.san else "1"]
    return ["1"]


def make_pnu(sgg: str, bjdong_code: str, plat_gb: str, bun: str, ji: str) -> str | None:
    """코드로 PNU 만들기(대지구분은 건축물대장식 0=대지·1=산)."""
    cands = plat_gb_candidates(plat_gb, "", None)
    b, j = _int(bun) or 0, _int(ji) or 0
    sgg, bj = _digits(sgg), _digits(bjdong_code)
    if len(bj) == 10:
        sgg, bj = bj[:5], bj[5:]
    if not cands or len(sgg) != 5 or len(bj) != 5 or not (0 < b <= 9999 and 0 <= j <= 9999):
        return None
    return f"{sgg}{bj}{cands[0]}{b:04d}{j:04d}"


class Locator:
    """한 행의 위치 열 → PNU. 코드가 있으면 코드로, 없으면 이름 사전으로."""

    def __init__(self, col: dict[str, int], scope: set[str], sgg_by_name: dict[str, str],
                 names: dict[tuple[str, str], str], parcels: set[str]):
        self.col, self.scope, self.sgg_by_name, self.names, self.parcels = col, scope, sgg_by_name, names, parcels
        self.has_codes = "bjdong_cd" in col
        self.learned: set[tuple[str, str]] = set()

    def sgg_of(self, g: Getter) -> str | None:
        sgg = _digits(g("sigungu_cd"))
        bj = _digits(g("bjdong_cd"))
        if len(bj) == 10:
            return bj[:5]
        if len(sgg) == 5:
            return sgg
        name = g("sigungu_nm").replace("서울특별시", "").strip()
        if name in self.sgg_by_name:
            return self.sgg_by_name[name]
        plat = bjdong.parse_plat(g("plat_plc"))
        return self.sgg_by_name.get(plat.gu) if plat else None

    def pnu_of(self, g: Getter, sgg: str) -> tuple[str | None, str]:
        plat = bjdong.parse_plat(g("plat_plc"))
        bj = _digits(g("bjdong_cd"))
        if len(bj) == 10:
            bj = bj[5:]
        if len(bj) == 5:
            if plat and plat.dong:
                self.learned.add((sgg + bj, plat.dong))
        else:
            dong = g("bjdong_nm").split()[-1] if g("bjdong_nm").strip() else (plat.dong if plat else "")
            code = self.names.get((sgg, dong))
            if not code:
                return None, f"법정동 코드 없음({dong or '?'})"
            bj = code[5:]
        main, sub = _int(g("bun")), _int(g("ji"))
        if main is None and plat is not None:
            main, sub = plat.main, plat.sub
        if not main or main > 9999 or (sub or 0) < 0 or (sub or 0) > 9999:
            return None, "번지 없음"
        cands = plat_gb_candidates(g("plat_gb_cd"), g("plat_gb_nm"), plat)
        if not cands:
            return None, "블록 지번"
        pnus = [f"{sgg}{bj}{c}{main:04d}{(sub or 0):04d}" for c in cands]
        for p in pnus:
            if p in self.parcels:
                return p, ""
        return None, f"필지 없음({pnus[0]})"


def road_address(g: Getter, gu: str) -> str:
    """도로명 주소 한 열이 있으면 그대로, 없으면 도로명 + 건물번호로 만든다('지하' 건물은 '지하'를 붙임)."""
    direct = g("new_plat_plc")
    if direct:
        return direct
    name, main = g("road_name").replace(" ", ""), _int(g("road_main"))
    if not name or not main:
        return ""
    sub = _int(g("road_sub")) or 0
    under = "지하 " if "지하" in g("road_ugrnd") else ""
    return f"서울특별시 {gu} {name} {under}{main}" + (f"-{sub}" if sub else "")


def _getter(col: dict[str, int], r: list[str]) -> Getter:
    def g(k: str) -> str:
        i = col.get(k)
        return r[i].strip() if i is not None and i < len(r) else ""

    return g


def classify_file(header: list[str]) -> str | None:
    normed = {norm_header(h) for h in header}

    def has(aliases: tuple[str, ...]) -> bool:
        return any(norm_header(a) in normed for a in aliases)

    if (has(C.FLOOR["flr_no"]) or has(C.FLOOR["flr_no_nm"])) and has(C.FLOOR["purps"]):
        return "floor"
    if has(C.ZONE_LEDGER["zone_nm"]):
        return "zone"
    if has(C.TITLE["main_purps"]) and has(C.TITLE["bld_pk"]):
        return "title"
    return None


def is_main_building(g: Getter) -> bool:
    nm, cd = g("main_atch"), g("main_atch_cd")
    if nm:
        return "부속" not in nm
    if cd:
        return cd.strip() not in ("1", "1.0")  # 0 = 주건축물, 1 = 부속건축물
    return True


def parse_floor(g: Getter) -> tuple[str, int] | None:
    gb_text = g("flr_gb_nm") or {"10": "지하", "20": "지상", "30": "옥탑"}.get(g("flr_gb_cd"), "")
    name = g("flr_no_nm")
    if "옥탑" in gb_text or "옥탑" in name or name.upper().startswith("PH"):
        return None
    no = _int(g("flr_no"))
    if no is None and name:
        m = re.search(r"(\d+)", name)
        if not m:
            return None
        no = int(m.group(1))
        if not gb_text and (name.startswith("지") or name.upper().startswith("B")):
            gb_text = "지하"
    if no is None:
        return None
    if no < 0:
        gb_text, no = "지하", -no
    if no < 1:
        return None
    return ("지하" if "지하" in gb_text else "지상"), no


def run(ctx: Ctx) -> None:
    con = connect(ctx)
    scope = set(in_scope_codes(con))
    gus = gu_names(con)
    sgg_by_name = {v: k for k, v in gus.items() if k in scope}
    parcels = {r[0] for r in con.execute("SELECT pnu FROM parcel")}
    over = load_overrides(ctx.raw)
    files = list_files(ctx.raw / "D3_building", TABLE_SUFFIXES)
    if not files:
        raise StepError("raw/D3_building 에 건축물대장 파일이 없어요(표제부·층별개요).")
    kinds: dict[str, list[tuple[Path, list[str]]]] = defaultdict(list)
    for f in files:
        header, rows = open_table(f, over)
        for _ in rows:  # 파일 핸들을 닫기 위해 한 줄만 읽고 끝낸다
            break
        kind = classify_file(header)
        if kind is None:
            ctx.say(f"  {f.name}: 표제부·층별개요·지역지구구역 중 무엇인지 몰라 건너뜀(헤더: {header[:8]}…)")
        else:
            kinds[kind].append((f, header))
    if not kinds.get("title") or not kinds.get("floor"):
        found = {k: [p.name for p, _ in v] for k, v in kinds.items()}
        raise StepError(f"표제부와 층별개요 파일이 모두 필요해요. 찾은 것: {found}\n"
                        "  헤더 없는 파일이면 raw/columns.json의 \"headers\"로 열 이름을 알려 주세요(python -m pipeline.run --inspect 참고).")

    # 코드가 있는 파일을 먼저 읽어 법정동 이름을 배우고, 이름만 있는 파일은 그다음에 읽는다
    def plan(kind: str, spec: dict, required: tuple[str, ...]) -> list[tuple[Path, dict[str, int]]]:
        out = []
        for f, header in kinds.get(kind, []):
            col = resolve_columns(header, spec, required, "D3_building", f, over)
            if not ("bjdong_cd" in col or "bjdong_nm" in col or "plat_plc" in col):
                msg = f"{f.name}: 위치 열(법정동코드·법정동명·대지위치 중 하나)을 찾지 못했어요. 헤더: {header[:40]}"
                if kind == "zone":  # 검증용 선택 자료는 건너뛴다
                    ctx.say("  " + msg + " → 건너뜀")
                    continue
                raise StepError(msg)
            out.append((f, col))
        return sorted(out, key=lambda t: (0 if "bjdong_cd" in t[1] else 1, t[0].name))

    # ---- 표제부
    buildings: dict[str, tuple] = {}
    addrs: dict[str, tuple[str, str]] = {}
    unjoined: list[tuple] = []
    reasons = Counter()
    total = skipped_annex = 0
    names_ready = False
    learned: set[tuple[str, str]] = set()
    for f, col in plan("title", C.TITLE, C.TITLE_REQUIRED):
        if "bjdong_cd" not in col and not names_ready:
            with con:
                conflicts = bjdong.add_pairs(con, learned, "D3")
            bjdong.report_conflicts(ctx, conflicts)
            bjdong.require(con, f.name)
            names_ready = True
        loc = Locator(col, scope, sgg_by_name, bjdong.name_index(con), parcels)
        _, rows = open_table(f, over)
        for r in rows:
            g = _getter(col, r)
            sgg = loc.sgg_of(g)
            if sgg not in scope:
                continue
            if "총괄" in g("regstr_kind"):
                continue
            if not is_main_building(g):
                skipped_annex += 1
                continue
            total += 1
            pk = g("bld_pk")
            pnu, why = loc.pnu_of(g, sgg)
            if not pk or pnu is None:
                why = why or "PK 없음"
                reasons[why.split("(")[0]] += 1
                if len(unjoined) < 50000:
                    unjoined.append((pk, pnu or "", why, g("plat_plc"), g("new_plat_plc")))
                continue
            if pk in buildings:
                continue
            gb_text = g("regstr_gb") + g("regstr_kind")
            kind = "집합" if ("집합" in gb_text or g("regstr_kind") in ("표제부", "전유부")) else "일반"
            road = road_address(g, gus.get(sgg, ""))
            buildings[pk] = (pk, pnu, kind, g("bld_name") or None, g("dong_name") or None,
                             road or None, g("main_purps") or None,
                             _int(g("grnd_flr")), _int(g("ugrnd_flr")), g("use_apr_day") or None)
            addrs[pk] = (road, g("plat_plc"))
        learned |= loc.learned
    with con:
        conflicts = bjdong.add_pairs(con, learned, "D3")
    bjdong.report_conflicts(ctx, conflicts)
    rate = len(buildings) / total if total else 0.0

    # ---- 층별개요(PK로 표제부와 잇는다)
    use_map = load_use_map(ctx.rules)
    floors: dict[tuple[str, str, int], list[tuple[str, str | None, float | None]]] = defaultdict(list)
    other = Counter()
    skipped_rooftop = 0
    for f, header in kinds["floor"]:
        col = resolve_columns(header, C.FLOOR, C.FLOOR_REQUIRED, "D3_building", f, over)
        if "flr_no" not in col and "flr_no_nm" not in col:
            raise StepError(f"{f.name}: 층번호 열을 찾지 못했어요. 헤더: {header[:40]}")
        _, rows = open_table(f, over)
        for r in rows:
            g = _getter(col, r)
            pk = g("bld_pk")
            if pk not in buildings:
                continue
            fl = parse_floor(g)
            if fl is None:
                skipped_rooftop += 1
                continue
            purps = g("purps")
            if not purps:
                continue
            area = g("area")
            try:
                area_v = float(area) if area else None
            except ValueError:
                area_v = None
            floors[(pk, fl[0], fl[1])].append((purps, g("etc_purps") or None, area_v))
            if classify_use(purps, area_v, use_map) == "기타":
                other[purps] += 1

    # ---- 지역지구구역(검증용, 선택)
    ledger: set[tuple[str, str]] = set()
    for f, col in plan("zone", C.ZONE_LEDGER, C.ZONE_LEDGER_REQUIRED):
        if "bjdong_cd" not in col:
            bjdong.require(con, f.name)
        loc = Locator(col, scope, sgg_by_name, bjdong.name_index(con), parcels)
        _, rows = open_table(f, over)
        for r in rows:
            g = _getter(col, r)
            sgg = loc.sgg_of(g)
            if sgg not in scope:
                continue
            gb = g("gb_nm")
            if gb and "지역" not in gb:  # 지구·구역은 빼고 용도지역만
                continue
            zone = g("zone_nm").replace(" ", "")
            if zone not in config.ZONE_NAMES:  # '도시지역'·'일반주거지역' 같은 상위 분류나 빈 값은 비교에 못 쓴다
                continue
            pnu, _why = loc.pnu_of(g, sgg)
            if pnu:
                ledger.add((pnu, zone))

    with con:
        for t in ("building_floor", "building", "stg_building_addr", "stg_ledger_zone"):
            con.execute(f"DELETE FROM {t}")
        con.executemany("INSERT INTO building VALUES (?,?,?,?,?,?,?,?,?,?)", [buildings[k] for k in sorted(buildings)])
        con.executemany("INSERT INTO stg_building_addr VALUES (?,?,?)", [(k, *addrs[k]) for k in sorted(addrs)])
        n_floor = 0
        for key in sorted(floors):
            rows_ = sorted(floors[key], key=lambda t: (t[0], t[1] or "", t[2] if t[2] is not None else -1.0))
            for seq, (purps, etc, area) in enumerate(rows_, 1):
                con.execute("INSERT INTO building_floor VALUES (?,?,?,?,?,?,?,?)",
                            (key[0], key[1], key[2], seq, purps, etc, classify_use(purps, area, use_map), area))
                n_floor += 1
        con.executemany("INSERT INTO stg_ledger_zone VALUES (?,?)", sorted(ledger))
        set_metric(con, "building_join", {"title_rows": total, "joined": len(buildings), "rate": round(rate, 4),
                                          "annex_skipped": skipped_annex, "reasons": dict(sorted(reasons.items()))})
        set_metric(con, "floor_rows", n_floor)
        set_metric(con, "floor_buildings", len({k[0] for k in floors}))
    con.close()
    write_csv(ctx.reports / "unjoined_buildings.csv", ["bld_pk", "pnu", "reason", "대지위치", "도로명대지위치"], sorted(unjoined))
    write_csv(ctx.reports / "use_class_other.csv", ["주용도명", "층 수"], sorted(other.items(), key=lambda t: (-t[1], t[0])))
    ctx.say(f"  표제부(주건축물) {total:,}건 중 필지 조인 {len(buildings):,}건({rate:.1%}), 층별 {n_floor:,}행"
            f"{f', 부속건축물 {skipped_annex:,}건 제외' if skipped_annex else ''}"
            f"{f', 옥탑 등 {skipped_rooftop:,}행 제외' if skipped_rooftop else ''}"
            f"{f', 지역지구구역 {len(ledger):,}건' if ledger else ''}")
    if reasons:
        ctx.say("  조인 실패 사유: " + ", ".join(f"{k} {v:,}" for k, v in reasons.most_common(4)) + " (reports/unjoined_buildings.csv)")
    if total >= 10 and rate < MIN_JOIN_RATE:
        raise StepError(
            f"건축물대장과 필지의 조인율이 {rate:.1%}로 너무 낮아요(기준 {MIN_JOIN_RATE:.0%}). PNU 만들기가 어긋났을 가능성이 커요.\n"
            "  reports/unjoined_buildings.csv의 사유와 대지위치를 보고, 열 연결(raw/columns.json)이나 법정동 사전(raw/ref)을 확인하세요."
        )


if __name__ == "__main__":
    from .run import main_single

    main_single("03")
