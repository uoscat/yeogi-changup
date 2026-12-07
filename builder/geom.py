"""순수 파이썬 평면 기하(EPSG:5186 미터 좌표). 빌드 전용이며 런타임에는 쓰지 않는다.

샘플 빌드와 소규모 검증용이다. 실데이터(수만 필지)는 08_distances에서 shapely + 공간 인덱스로
같은 정의(필지 폴리곤 → 출입문 점·학교 경계 최단거리)를 계산하고, 이 모듈로 표본을 교차 검증한다.
"""
from __future__ import annotations

import math
import re

Point = tuple[float, float]
Ring = list[Point]
Polygon = list[Ring]          # [바깥 고리, 구멍1, …]
MultiPolygon = list[Polygon]

_NUM = r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"


def rect(x0: float, y0: float, x1: float, y1: float) -> Polygon:
    if not (x1 > x0 and y1 > y0):
        raise ValueError(f"잘못된 사각형: {(x0, y0, x1, y1)}")
    return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]


def _parse_ring(text: str) -> Ring:
    pts = []
    for pair in text.split(","):
        xs = re.findall(_NUM, pair)
        if len(xs) < 2:
            raise ValueError(f"WKT 좌표 오류: {pair!r}")
        pts.append((float(xs[0]), float(xs[1])))
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    return pts


def parse_wkt(wkt: str) -> MultiPolygon:
    s = wkt.strip()
    head = s.split("(", 1)[0].strip().upper()
    if head not in ("POLYGON", "MULTIPOLYGON"):
        raise ValueError(f"지원하지 않는 WKT: {head}")
    polys: MultiPolygon = []
    body = s[s.index("("):]
    if head == "POLYGON":
        groups = [body[1:-1]]
    else:
        groups = re.findall(r"\(\s*(\(.*?\)(?:\s*,\s*\(.*?\))*)\s*\)", body[1:-1])
    for g in groups:
        rings = re.findall(r"\(([^()]*)\)", g)
        polys.append([_parse_ring(r) for r in rings])
    return polys


def _num(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".")


def to_wkt(mp: MultiPolygon) -> str:
    def ring(r: Ring) -> str:
        return "(" + ", ".join(f"{_num(x)} {_num(y)}" for x, y in r) + ")"

    def poly(p: Polygon) -> str:
        return "(" + ", ".join(ring(r) for r in p) + ")"

    if len(mp) == 1:
        return "POLYGON " + poly(mp[0])
    return "MULTIPOLYGON (" + ", ".join(poly(p) for p in mp) + ")"


def ring_signed_area(r: Ring) -> float:
    return 0.5 * sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(r, r[1:]))


def area(mp: MultiPolygon) -> float:
    return sum(abs(ring_signed_area(p[0])) - sum(abs(ring_signed_area(h)) for h in p[1:]) for p in mp)


def centroid(mp: MultiPolygon) -> Point:
    """바깥 고리 면적 가중 중심. 사각형·볼록 필지에서는 필지 안에 든다."""
    ax = ay = at = 0.0
    for p in mp:
        r = p[0]
        a = ring_signed_area(r)
        if a == 0:
            continue
        cx = sum((x1 + x2) * (x1 * y2 - x2 * y1) for (x1, y1), (x2, y2) in zip(r, r[1:])) / (6 * a)
        cy = sum((y1 + y2) * (x1 * y2 - x2 * y1) for (x1, y1), (x2, y2) in zip(r, r[1:])) / (6 * a)
        ax += cx * abs(a)
        ay += cy * abs(a)
        at += abs(a)
    if at == 0:
        raise ValueError("면적이 0인 폴리곤")
    return ax / at, ay / at


def _point_in_ring(pt: Point, r: Ring) -> bool:
    x, y = pt
    inside = False
    for (x1, y1), (x2, y2) in zip(r, r[1:]):
        if (y1 > y) != (y2 > y):
            xin = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xin:
                inside = not inside
    return inside


def point_in(pt: Point, mp: MultiPolygon) -> bool:
    return any(_point_in_ring(pt, p[0]) and not any(_point_in_ring(pt, h) for h in p[1:]) for p in mp)


def _seg_point(p: Point, a: Point, b: Point) -> float:
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _orient(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_seg(a: Point, b: Point, c: Point) -> bool:
    return min(a[0], b[0]) <= c[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= c[1] <= max(a[1], b[1])


def _segs_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    o1, o2, o3, o4 = _orient(a, b, c), _orient(a, b, d), _orient(c, d, a), _orient(c, d, b)
    if ((o1 > 0) != (o2 > 0)) and ((o3 > 0) != (o4 > 0)) and o1 != 0 and o2 != 0 and o3 != 0 and o4 != 0:
        return True
    return ((o1 == 0 and _on_seg(a, b, c)) or (o2 == 0 and _on_seg(a, b, d))
            or (o3 == 0 and _on_seg(c, d, a)) or (o4 == 0 and _on_seg(c, d, b)))


def _edges(mp: MultiPolygon):
    for p in mp:
        for r in p:
            yield from zip(r, r[1:])


def point_distance(pt: Point, mp: MultiPolygon) -> float:
    """점 → 폴리곤 최단거리. 안에 있으면 0."""
    if point_in(pt, mp):
        return 0.0
    return min(_seg_point(pt, a, b) for a, b in _edges(mp))


def polygon_distance(a: MultiPolygon, b: MultiPolygon) -> float:
    """폴리곤 ↔ 폴리곤 최단거리. 겹치거나 맞닿으면 0."""
    if any(point_in(v, b) for p in a for v in p[0]) or any(point_in(v, a) for p in b for v in p[0]):
        return 0.0
    best = math.inf
    edges_b = list(_edges(b))
    for p1, p2 in _edges(a):
        for q1, q2 in edges_b:
            if _segs_intersect(p1, p2, q1, q2):
                return 0.0
            best = min(best, _seg_point(p1, q1, q2), _seg_point(p2, q1, q2),
                       _seg_point(q1, p1, p2), _seg_point(q2, p1, p2))
    return best
