"""06 학교: 운영 중인 학교·유치원을 주소로 PNU에 맞추고, 실패하면 위경도가 들어가는 필지(없으면 30m 안 가장 가까운 필지)로 맞춘다.
같은 학교의 부지는 맞춘 필지에서 시작해 맞닿은 학교용지(지목 '학') 필지를 이어 붙여 만든다.

- D5 전국초중등학교위치표준데이터: 운영상태 '운영'만, 서울 학교만. 같은 열 이름으로 적은 대학 목록 CSV도 함께 읽는다.
- D6 서울시 유치원 일반현황: 위경도가 없으면 주소로만 맞춘다.
- 대상 구 필지에서 멀리 있는 학교(약 600m 밖)는 거리 판정에 쓰이지 않아 넣지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict, deque

from startup_check.normalize import address_key, parse_address

from . import columns as C
from . import config
from .util import (Ctx, StepError, connect, gu_names, list_files, load_overrides, open_table, resolve_columns,
                   set_metric, write_csv)

TABLE_SUFFIXES = (".csv", ".txt", ".xlsx")


def map_level(raw: str) -> str | None:
    s = (raw or "").replace(" ", "")
    for key, level in (("유치원", "유치원"), ("초등", "초등학교"), ("중학", "중학교"), ("고등", "고등학교"),
                       ("특수", "특수학교"), ("대학", "대학"), ("각종", "각종학교")):
        if key in s:
            return level
    return None


def match_address_all(con, text: str, gus: dict[str, str]) -> list[str]:
    """주소 문자열 → 그 주소를 가진 PNU 전부(정렬). 단지처럼 한 주소가 여러 필지에 걸치면 여러 개."""
    pa = parse_address(text or "")
    if pa.kind not in ("road", "jibun"):
        return []
    key = address_key(pa.kind, pa.name, pa.san, pa.main_no, pa.sub_no)
    pnus = sorted({r[0] for r in con.execute(
        "SELECT pnu FROM address_index WHERE addr_type = ? AND addr_key = ?", (pa.kind, key))})
    if pa.gu:
        pnus = [p for p in pnus if gus.get(p[:5]) == pa.gu]
    return pnus


def match_address(con, text: str, gus: dict[str, str]) -> str | None:
    """주소 문자열 → PNU(주소 사전에 정확히 하나일 때만)."""
    pnus = match_address_all(con, text, gus)
    return pnus[0] if len(pnus) == 1 else None


def road_key(text: str) -> str | None:
    pa = parse_address(text or "")
    return address_key("road", pa.name, pa.san, pa.main_no, pa.sub_no) if pa.kind == "road" else None


def grow_sites(growers: list[tuple[str, str, tuple[float, float], bool]], adj: dict[str, list[str]],
               rep: dict[str, tuple[float, float]], radius: float, max_parcels: int,
               big: frozenset[str] | set[str] = frozenset()
               ) -> tuple[dict[str, list[str]], dict[str, dict[str, int]]]:
    """학교 부지 = 씨앗 필지에서 맞닿은 학교용지를 이어 붙인 것. 두 가지 제한을 둔다.

    growers: (school_id, 씨앗 PNU, 기준점 xy, 나눠 가지는 학교인지)
    1) 대표점이 기준점에서 radius보다 먼 학교용지는 붙이지 않는다(맞닿은 대학 캠퍼스로 번지지 않게).
    2) 나눠 가지는 학교끼리 같은 필지에 닿으면 기준점이 가장 가까운 학교 하나에만 준다(자기 씨앗은 늘 자기 것).
       유치원·대학(보호구역 예외 학교급)은 나눠 가지지 않는다 — 나누면 예외 아닌 학교의 부지가 줄어 보호구역을 놓친다.
    big: 큰 필지(대학과 한 필지인 캠퍼스 등). 대표점이 멀어도 붙이고 나누지도 않는다 — 나중에 학교마다 자기 점 주변만 잘라 쓴다.
    반환: 학교별 부지 PNU 목록(정렬), 학교별 {'far': 반경 밖이라 뺀 필지 수, 'given': 더 가까운 학교에 준 필지 수}
    """
    cand: dict[str, set[str]] = {}
    stats: dict[str, dict[str, int]] = {}
    for sid, seed, (ax, ay), _ in growers:
        got, far = {seed}, set()
        q = deque([seed])
        while q and len(got) < max_parcels:
            for nb in sorted(adj.get(q.popleft(), ())):
                if nb in got or nb in far:
                    continue
                x, y = rep[nb]
                if nb not in big and ((x - ax) ** 2 + (y - ay) ** 2) ** 0.5 > radius:
                    far.add(nb)
                    continue
                got.add(nb)
                q.append(nb)
                if len(got) >= max_parcels:
                    break
        cand[sid] = got
        stats[sid] = {"far": len(far), "given": 0}

    owner: dict[str, tuple[float, str]] = {}
    for sid, seed, (ax, ay), compete in growers:
        if not compete:
            continue
        for p in cand[sid]:
            x, y = rep[p]
            key = (round(((x - ax) ** 2 + (y - ay) ** 2) ** 0.5, 3), sid)
            if p not in owner or key < owner[p]:
                owner[p] = key
    sites: dict[str, list[str]] = {}
    for sid, seed, _, compete in growers:
        keep = {p for p in cand[sid] if p == seed or not compete or p in big or owner[p][1] == sid}
        stats[sid]["given"] = len(cand[sid]) - len(keep)
        sites[sid] = sorted(keep)
    return sites, stats


def _num(text: str) -> float | None:
    try:
        v = float(text)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _sid(prefix: str, *parts: str) -> str:
    return prefix + hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:10]


def run(ctx: Ctx) -> None:
    con = connect(ctx)
    be = ctx.backend
    over = load_overrides(ctx.raw)
    gus = gu_names(con)

    entries: list[dict] = []
    for f in list_files(ctx.raw / "D5_school", TABLE_SUFFIXES):
        header, rows = open_table(f, over)
        col = resolve_columns(header, C.SCHOOL, C.SCHOOL_REQUIRED, "D5_school", f, over)
        g = lambda r, k: (r[col[k]].strip() if k in col and col[k] < len(r) else "")  # noqa: E731
        for r in rows:
            if "status" in col and g(r, "status") and g(r, "status") != "운영":
                continue
            addr = g(r, "road_addr") or g(r, "jibun_addr")
            if not (addr.startswith("서울") or "서울" in g(r, "office")):
                continue
            level = map_level(g(r, "level"))
            if level is None:
                continue
            entries.append({"id": g(r, "school_id") or _sid("S-", g(r, "name"), addr), "name": g(r, "name"),
                            "level": level, "road": g(r, "road_addr"), "jibun": g(r, "jibun_addr"),
                            "office": g(r, "office"), "lat": _num(g(r, "lat")), "lon": _num(g(r, "lon")),
                            "src": "D5_school"})
    for f in list_files(ctx.raw / "D6_kinder", TABLE_SUFFIXES):
        header, rows = open_table(f, over)
        col = resolve_columns(header, C.KINDER, C.KINDER_REQUIRED, "D6_kinder", f, over)
        g = lambda r, k: (r[col[k]].strip() if k in col and col[k] < len(r) else "")  # noqa: E731
        for r in rows:
            status = g(r, "status")
            if status and not status.startswith("운영") and status not in ("Y", "y"):
                continue
            entries.append({"id": g(r, "kinder_id") or _sid("KG-", g(r, "name"), g(r, "addr")), "name": g(r, "name"),
                            "level": "유치원", "road": g(r, "addr"), "jibun": "", "office": g(r, "office"),
                            "lat": _num(g(r, "lat")), "lon": _num(g(r, "lon")), "src": "D6_kinder"})
    if not entries:
        raise StepError("raw/D5_school(학교)·D6_kinder(유치원)에서 서울의 운영 중인 학교를 찾지 못했어요.")

    parcel_rows = con.execute("SELECT pnu, sgg_code, rep_x, rep_y, area_m2, geom_wkt FROM parcel ORDER BY pnu").fetchall()
    pnus = [r["pnu"] for r in parcel_rows]
    pindex = {p: i for i, p in enumerate(pnus)}
    pgeoms = be.from_wkt([r["geom_wkt"] for r in parcel_rows])
    scope_names = [gus[c] for c in sorted(gus) if c in {r[0] for r in con.execute("SELECT sgg_code FROM sgg_scope WHERE in_scope = 1")}]
    pb = be.bounds(pgeoms)
    extent = (min(b[0] for b in pb), min(b[1] for b in pb), max(b[2] for b in pb), max(b[3] for b in pb))
    school_land = [r[0] for r in con.execute("SELECT pnu FROM stg_parcel_extra WHERE jimok = '학' ORDER BY pnu") if r[0] in pindex]
    land_idx = {p: i for i, p in enumerate(school_land)}

    # 학교 점(위경도 → EPSG:5186)
    has_ll = [e for e in entries if e["lat"] is not None and e["lon"] is not None]
    xs, ys = be.lonlat_to_xy([e["lon"] for e in has_ll], [e["lat"] for e in has_ll])
    for e, x, y in zip(has_ll, xs, ys):
        e["x"], e["y"] = x, y

    # 씨앗 필지 1) 주소
    for e in entries:
        e["seed"], e["how"], e["extra"], e["expand"] = None, "", [], e["level"] != "유치원"
        for text in (e["road"], e["jibun"]):
            cands = match_address_all(con, text, gus) if text else []
            if len(cands) == 1:
                e["seed"], e["how"] = cands[0], "address"
                break
            if len(cands) > 1 and e["lat"] is None:
                # 위경도가 없는데(유치원) 단지 주소가 여러 필지에 걸치면 모두 부지로 본다 — 거리를 가깝게 잡아 보호구역을 놓치지 않게
                e["seed"], e["how"], e["extra"] = cands[0], f"address×{len(cands)}", cands[1:config.SITE_MAX_PARCELS]
                break
    # 2) 주소로 찾은 필지가 위경도 점에서 멀면 주소를 믿지 않는다(대학 캠퍼스·다른 건물 주소에 맞은 경우)
    chk = [e for e in entries if e["how"] == "address" and "x" in e]
    if chk:
        ds = be.distances(be.points([e["x"] for e in chk], [e["y"] for e in chk]), [pgeoms[pindex[e["seed"]]] for e in chk])
        for e, d in zip(chk, ds):
            if d > config.SCHOOL_ADDR_POINT_MAX_M:
                e["addr_far"], e["seed"], e["how"] = round(d, 1), None, ""
    # 3) 점이 든 필지가 학교용지면 그 필지 → 4) 30m 안 가장 가까운 학교용지 → 5) 점이 든 필지 → 6) 30m 안 가장 가까운 필지
    need_pt = [e for e in entries if e["seed"] is None and "x" in e]
    for e, j in zip(need_pt, be.point_in_which(pgeoms, [e["x"] for e in need_pt], [e["y"] for e in need_pt])):
        e["pt_parcel"] = pnus[j] if j is not None else None
        if j is not None and pnus[j] in land_idx:
            e["seed"], e["how"] = pnus[j], "point"

    def nearest(cands: list[dict], pool: list[str], label: str) -> None:
        if not cands or not pool:
            return
        pts = be.points([e["x"] for e in cands], [e["y"] for e in cands])
        best: dict[int, tuple[float, int]] = {}
        for i, j, d in be.pairs_within(pts, [pgeoms[pindex[p]] for p in pool], config.SCHOOL_NEAREST_M):
            if i not in best or (d, j) < best[i]:
                best[i] = (d, j)
        for i, (d, j) in best.items():
            cands[i]["seed"], cands[i]["how"] = pool[j], f"{label} {d:.1f}m"

    nearest([e for e in entries if e["seed"] is None and "x" in e], school_land, "nearest")
    for e in entries:
        if e["seed"] is None and e.get("pt_parcel"):
            e["seed"], e["how"] = e["pt_parcel"], "point"
    nearest([e for e in entries if e["seed"] is None and "x" in e], pnus, "nearest")

    # 병설유치원처럼 학교와 주소가 같은 유치원은 그 학교 부지를 쓴다(유치원 자료에는 위경도가 없다)
    by_road = {}
    for e in sorted(entries, key=lambda e: (e["level"] == "유치원", e["id"])):
        k = road_key(e["road"])
        if k and e["seed"] is not None and e["level"] != "유치원":
            by_road.setdefault(k, e)
    for e in entries:
        k = road_key(e["road"])
        if e["seed"] is None and k in by_road:
            host = by_road[k]
            e["seed"], e["how"], e["extra"], e["host"] = host["seed"], f"same-address:{host['id']}", host["extra"], host["id"]

    # 대상 구 근처 학교만 남긴다: 씨앗 필지를 찾은 학교(대상 구 필지이거나 남겨 둔 이웃 구 필지)
    near_scope = [e for e in entries if e["seed"] is not None]
    bx0, by0, bx1, by1 = extent
    unmatched = []
    for e in entries:
        if e["seed"] is not None:
            continue
        inside = "x" in e and bx0 <= e["x"] <= bx1 and by0 <= e["y"] <= by1
        if inside or any(gu in (e["road"] + " " + e["jibun"]) for gu in scope_names):
            unmatched.append(e)  # 범위 안인데 못 맞춘 학교만 보고한다(멀리 있는 학교는 거리 판정과 무관)

    # 학교용지 필지끼리 맞닿은 그래프
    adj: dict[str, list[str]] = defaultdict(list)
    for i, j in be.touch_pairs([pgeoms[pindex[p]] for p in school_land], config.SITE_TOUCH_M):
        adj[school_land[i]].append(school_land[j])
        adj[school_land[j]].append(school_land[i])

    # 같은 학교 ID가 두 번 나오면 처음 것만(정렬 순서 고정)
    uniq: list[dict] = []
    seen: set[str] = set()
    for e in sorted(near_scope, key=lambda e: (e["id"], e["name"])):
        if e["id"] not in seen:
            seen.add(e["id"])
            uniq.append(e)
    by_id = {e["id"]: e for e in uniq}

    def point_of(e: dict) -> tuple[float, float] | None:
        """학교 위치 점: 원천 위경도, 병설 유치원은 같은 주소 학교의 위경도."""
        if "x" in e:
            return (e["x"], e["y"])
        host = by_id.get(e.get("host", ""))
        return (host["x"], host["y"]) if host and "x" in host else None

    def anchor(e: dict) -> tuple[float, float]:
        pt = point_of(e)
        if pt is not None:
            return pt
        s = parcel_rows[pindex[e["seed"]]]
        return (s["rep_x"], s["rep_y"])

    # 부지 키우기: 학교용지 씨앗에서 맞닿은 학교용지를 기준점 반경 안에서만 붙이고, 겹치면 가까운 학교에 준다
    rep = {p: (parcel_rows[pindex[p]]["rep_x"], parcel_rows[pindex[p]]["rep_y"]) for p in school_land}
    growers = [(e["id"], e["seed"], anchor(e), e["level"] not in config.EXEMPT_FOR_REGULATED)
               for e in uniq if e["expand"] and "host" not in e and e["seed"] in land_idx]
    big_land = {p for p in school_land if parcel_rows[pindex[p]]["area_m2"] > config.SITE_AREA_PER_SCHOOL_MAX}
    grown, grow_stats = grow_sites(growers, adj, rep, config.SITE_RADIUS_M, config.SITE_MAX_PARCELS, big_land)

    sites: dict[str, list[str]] = {}
    for e in sorted(uniq, key=lambda e: ("host" in e, e["id"])):  # 병설 유치원은 학교 부지가 정해진 뒤에
        if "host" in e and e["host"] in sites:
            sites[e["id"]] = sites[e["host"]]
        else:
            sites[e["id"]] = sorted({*grown.get(e["id"], [e["seed"]]), *[p for p in e["extra"] if p in pindex]})
    owners: dict[str, list[str]] = defaultdict(list)
    for sid in sorted(sites):
        for p in sites[sid]:
            owners[p].append(sid)

    # 큰 필지 잘라 쓰기: 대학과 한 필지인 캠퍼스처럼 학교 하나로 보기엔 너무 큰 필지는 그 학교 점에서 반경 안쪽만 부지로 본다.
    #  - 씨앗 필지: 그 필지를 씨앗으로 쓰는 학교 수로 나눈 면적이 기준을 넘을 때(대원처럼 여러 학교가 한 캠퍼스를 쓰면 통째로)
    #  - 맞닿아 붙은 필지: 면적이 기준을 넘으면
    # 점이 없는 학교(유치원)는 자를 기준이 없어 필지 전체를 쓴다.
    seed_n: dict[str, int] = defaultdict(int)
    for e in uniq:
        if point_of(e) is not None and "host" not in e:
            seed_n[e["seed"]] += 1

    def is_big(p: str, e: dict) -> bool:
        a = parcel_rows[pindex[p]]["area_m2"]
        return a / max(1, seed_n.get(p, 1)) > config.SITE_AREA_PER_SCHOOL_MAX if p == e["seed"] else a > config.SITE_AREA_PER_SCHOOL_MAX
    # 같은 점을 쓰는 학교가 여럿이면(경희 초·중·고처럼 원천 위경도가 한 점) 그 학교들 땅을 다 담도록 반경을 √학교 수 배로 넓힌다
    same_pt: dict[tuple[int, int], int] = defaultdict(int)
    for e in uniq:
        pt = point_of(e)
        if pt is not None and "host" not in e:
            same_pt[(round(pt[0]), round(pt[1]))] += 1

    def clip_radius(pt: tuple[float, float]) -> float:
        return config.SITE_CLIP_M * max(1, same_pt.get((round(pt[0]), round(pt[1])), 1)) ** 0.5

    school_rows, boundary_rows, point_rows, site_rows = [], [], [], []
    names = {e["id"]: e["name"] for e in uniq}
    for e in uniq:
        site = sites[e["id"]]
        sgg = e["seed"][:5]
        office = e["office"] or config.EDU_OFFICE_BY_GU.get(gus.get(sgg, ""), "")
        school_rows.append((e["id"], e["name"], e["level"], sgg, office or None, e["road"] or e["jibun"] or None, e["src"]))
        pt = point_of(e)
        parts, whole, cut = [], [], 0
        for p in site:
            g = pgeoms[pindex[p]]
            if pt is not None and is_big(p, e):
                c = be.clip_to_circle(g, pt[0], pt[1], clip_radius(pt))
                if c is not None:
                    parts.append(c)
                    cut += 1
                    continue
                if p != e["seed"]:  # 학교 점에서 반경 밖에만 걸친 큰 필지는 이 학교 땅이 아니다
                    cut += 1
                    continue
            parts.append(g)
            whole.append(p)
        union = be.union(parts)
        wkt = be.to_wkt(union)
        # pnu_list = 통째로 부지인 필지(08_distances가 자기 부지라 거리 계산에서 뺀다). 잘라 쓴 큰 필지는 넣지 않아
        # 그 필지의 나머지 땅(대학 캠퍼스 등)은 잘라 낸 학교 부지까지 거리 0m로 계산된다.
        boundary_rows.append((e["id"], json.dumps(whole), wkt))
        ax, ay = anchor(e)
        nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", wkt)]
        reach = max((((nums[k] - ax) ** 2 + (nums[k + 1] - ay) ** 2) ** 0.5 for k in range(0, len(nums) - 1, 2)), default=0.0)
        st = grow_stats.get(e["id"], {"far": 0, "given": 0})
        shared = sorted({names[o] for p in site for o in owners[p] if o != e["id"]})
        site_rows.append((e["id"], e["name"], e["level"], e["how"], e.get("addr_far", ""), e["seed"],
                          round(parcel_rows[pindex[e["seed"]]]["area_m2"]), len(site), cut, round(be.area([union])[0]),
                          round(reach, 1), st["far"], st["given"], " · ".join(shared)))
        if "x" in e:  # '|ll' = 원천 위경도에서 온 점(10_validate가 좌표계 점검에 씀)
            point_rows.append((e["id"], round(e["x"], 3), round(e["y"], 3), e["how"] + "|ll"))
        else:
            seed = parcel_rows[pindex[e["seed"]]]
            point_rows.append((e["id"], seed["rep_x"], seed["rep_y"], e["how"]))

    with con:
        for t in ("school_gate", "school_boundary", "school", "stg_school_point"):
            con.execute(f"DELETE FROM {t}")
        con.executemany("INSERT INTO school VALUES (?,?,?,?,?,?,?)", school_rows)
        con.executemany("INSERT INTO school_boundary VALUES (?,?,?)", boundary_rows)
        con.executemany("INSERT INTO stg_school_point VALUES (?,?,?,?)", point_rows)
        how = defaultdict(int)
        for e in near_scope:
            how[re.split(r"[ ×:]", e["how"])[0]] += 1
        trimmed = sum(1 for st in grow_stats.values() if st["far"])
        split = sum(1 for st in grow_stats.values() if st["given"])
        clipped = sum(1 for r in site_rows if r[8])
        addr_far = sum(1 for e in entries if "addr_far" in e)
        set_metric(con, "schools", {"loaded": len(entries), "kept": len(school_rows), "matched_by": dict(how),
                                    "unmatched": len(unmatched), "address_far_from_point": addr_far,
                                    "site_radius_trimmed": trimmed, "site_split": split, "site_clipped": clipped,
                                    "site_max_parcels": max((r[7] for r in site_rows), default=0)})
    con.close()
    write_csv(ctx.reports / "schools_unmatched.csv", ["id", "학교명", "학교급", "주소", "위도", "경도"],
              [(e["id"], e["name"], e["level"], e["road"] or e["jibun"], e["lat"], e["lon"]) for e in unmatched])
    write_csv(ctx.reports / "school_sites.csv",
              ["school_id", "학교명", "학교급", "매칭", "주소 필지~위경도 점(m, 멀어서 안 씀)", "씨앗 PNU", "씨앗 필지 면적(㎡)",
               "부지 필지 수", f"점에서 {config.SITE_CLIP_M:.0f}m로 잘라 쓴 큰 필지", "부지 면적(㎡)", "기준점~부지 끝(m)",
               f"반경 {config.SITE_RADIUS_M:.0f}m 밖이라 뺀 학교용지", "더 가까운 학교에 준 필지", "부지를 함께 쓰는 학교"],
              sorted(site_rows, key=lambda r: (-r[9], r[0])))
    levels = defaultdict(int)
    for r in school_rows:
        levels[r[2]] += 1
    ctx.say(f"  학교 {len(school_rows):,}곳 반영({dict(sorted(levels.items()))}), 주소 {how.get('address', 0)} · 점 {how.get('point', 0)}"
            f" · 근접 {how.get('nearest', 0)} · 같은 주소(병설) {how.get('same-address', 0)}로 매칭,"
            f" 매칭 실패 {len(unmatched):,}곳(reports/schools_unmatched.csv)")
    ctx.say(f"  부지: 주소 필지가 위경도에서 {config.SCHOOL_ADDR_POINT_MAX_M:.0f}m 넘게 떨어져 위경도로 맞춘 학교 {addr_far}곳,"
            f" 반경 {config.SITE_RADIUS_M:.0f}m 밖 학교용지를 뺀 학교 {trimmed}곳, 맞닿은 학교와 나눈 학교 {split}곳,"
            f" 큰 필지를 점에서 {config.SITE_CLIP_M:.0f}m(같은 점 학교가 여럿이면 √배)로 잘라 쓴 학교 {clipped}곳(reports/school_sites.csv)")
    small = [r for r in site_rows if r[2] not in ("유치원",) and r[9] < config.SITE_SMALL_WARN_M2]
    if small:
        ctx.say(f"  확인: 부지가 {config.SITE_SMALL_WARN_M2:,.0f}㎡보다 작은 학교 {len(small)}곳(유치원 제외) — 학교용지 지목이 아닌 땅이 부지에 있을 수 있어요"
                f"(reports/school_sites.csv 아래쪽)")

if __name__ == "__main__":
    from .run import main_single

    main_single("06")
