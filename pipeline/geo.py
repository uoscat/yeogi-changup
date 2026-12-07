"""공간 연산 어댑터.

- ShapelyBackend: 실제 빌드용. geopandas(파일 읽기)·pyproj(좌표 변환)·shapely 2(연산).
- PureBackend: 테스트·자가 점검용. GeoJSON(EPSG:5186·4326)과 볼록 다각형 겹침만 지원한다.
  실데이터(SHP, EPSG:5174, 복잡한 다각형)는 읽지 않고 설치 안내와 함께 멈춘다.

두 백엔드는 같은 함수 이름·같은 반환 형식을 쓰므로, 단계 스크립트는 백엔드를 몰라도 된다.
모든 결과는 입력 순서가 아니라 정렬된 (i, j) 순서로 돌려줘 결정론을 지킨다.
"""
from __future__ import annotations

import json
import math
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from builder import geom as pg
from builder import tm

from . import config
from .util import StepError


KOREAN_CPG = {"EUCKR", "CP949", "949", "MS949", "UHC", "KSC5601", "KSC56011987"}


def korean_legacy_encoding(shp: Path) -> bool:
    """SHP 문자열이 cp949 계열인지: .cpg가 없으면(국내 공공데이터 관례) 또는 .cpg가 EUC-KR·CP949면 True."""
    cpg = Path(shp).with_suffix(".cpg")
    if not cpg.exists():
        return True
    declared = re.sub(r"[^A-Z0-9]", "", cpg.read_text(encoding="ascii", errors="ignore").strip().upper())
    return declared in KOREAN_CPG


@dataclass
class Layer:
    props: list[dict[str, Any]]
    geoms: list[Any]
    source_crs: str


def get_backend(name: str | None = None) -> Any:
    if name in (None, "auto"):
        try:
            return ShapelyBackend()
        except ImportError:
            return PureBackend()
    if name == "shapely":
        try:
            return ShapelyBackend()
        except ImportError as exc:
            raise StepError("geopandas·shapely·pyproj가 없어요. pip install -r requirements-build.txt") from exc
    if name == "pure":
        return PureBackend()
    raise StepError(f"알 수 없는 공간 백엔드: {name}")


# ======================================================================== shapely

class ShapelyBackend:
    name = "shapely"

    def __init__(self) -> None:
        import geopandas  # noqa: F401
        import numpy as np
        import pyproj
        import shapely

        self.np, self.shapely, self.gpd, self.pyproj = np, shapely, geopandas, pyproj
        self.crs_5186 = pyproj.CRS.from_epsg(5186)
        self._ll_to_xy = pyproj.Transformer.from_crs(4326, 5186, always_xy=True)
        self._xy_to_ll = pyproj.Transformer.from_crs(5186, 4326, always_xy=True)

    # ---- 좌표계
    def normalize_crs(self, crs: Any) -> Any:
        CRS = self.pyproj.CRS
        if isinstance(crs, (int, float)) or (isinstance(crs, str) and crs.isdigit()):
            crs = f"EPSG:{int(crs)}"
        c = CRS.from_user_input(crs)
        epsg = c.to_epsg(min_confidence=70)
        if epsg == 5186:  # V-World 연속지적도(.prj가 ESRI 이름이어도 같은 좌표계) → 변환 없이 그대로
            return self.crs_5186
        if epsg == 5174:
            return CRS.from_proj4(config.PROJ_5174)
        if epsg == 2097:
            return CRS.from_proj4(config.PROJ_2097)
        ellipsoid = (c.ellipsoid.name if c.ellipsoid else "").lower()
        if "bessel" in ellipsoid:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                proj4 = c.to_proj4() or ""
            lon0 = re.search(r"\+lon_0=([-0-9.]+)", proj4)
            y0 = re.search(r"\+y_0=([-0-9.]+)", proj4)
            lon_0 = float(lon0.group(1)) if lon0 else None
            y_0 = float(y0.group(1)) if y0 else None
            if lon_0 is not None and y_0 == 500000.0 and abs(lon_0 - 127.0028902777778) < 1e-6:
                return CRS.from_proj4(config.PROJ_5174)
            if lon_0 is not None and y_0 == 500000.0 and abs(lon_0 - 127.0) < 1e-9:
                return CRS.from_proj4(config.PROJ_2097)
            raise StepError(f"Bessel 타원체 좌표계인데 원점을 알 수 없어요({proj4}). --crs 5174처럼 직접 지정하세요.")
        return c

    def _arr(self, geoms: Sequence[Any]) -> Any:
        arr = self.np.empty(len(geoms), dtype=object)
        arr[:] = list(geoms)
        return arr

    # ---- 읽기
    def read(self, path: Path, encoding: str | None = None, crs: Any = None, where: str | None = None,
             limit: int | None = None) -> Layer:
        path = Path(path)
        kwargs: dict[str, Any] = {}
        if encoding is None and path.suffix.lower() == ".shp" and korean_legacy_encoding(path):
            encoding = "cp949"  # .cpg가 없거나 EUC-KR이면 cp949로 읽는다(EUC-KR에 없는 한글도 깨지지 않게)
        if encoding:
            kwargs["encoding"] = encoding
        if limit:
            kwargs["rows"] = limit
        try:
            gdf = self.gpd.read_file(path, where=where, **kwargs) if where else self.gpd.read_file(path, **kwargs)
        except Exception as exc:  # noqa: BLE001
            if not where:
                raise StepError(f"{path.name}을(를) 읽지 못했어요: {exc}") from exc
            gdf = self.gpd.read_file(path, **kwargs)  # where를 못 받는 드라이버면 전체를 읽는다
        src = crs if crs is not None else gdf.crs
        if src is None:
            raise StepError(f"{path.name}: 좌표계 정보(.prj)가 없어요. --crs 5174처럼 지정해 다시 실행하세요.")
        src_crs = self.normalize_crs(src)
        gdf = gdf.set_crs(src_crs, allow_override=True)
        if not src_crs.equals(self.crs_5186):
            gdf = gdf.to_crs(self.crs_5186)
        geom_col = gdf.geometry.name
        geoms = list(gdf.geometry.values)
        records = gdf.drop(columns=[geom_col]).to_dict("records")
        keep = [i for i, g in enumerate(geoms) if g is not None and not g.is_empty]
        geoms = list(self.shapely.force_2d(self._arr([geoms[i] for i in keep])))
        return Layer([records[i] for i in keep], geoms, src_crs.to_string())

    # ---- 좌표·기본 연산
    def points(self, xs: Sequence[float], ys: Sequence[float]) -> list[Any]:
        return list(self.shapely.points(self.np.asarray(xs, float), self.np.asarray(ys, float)))

    def lonlat_to_xy(self, lons: Sequence[float], lats: Sequence[float]) -> tuple[list[float], list[float]]:
        x, y = self._ll_to_xy.transform(self.np.asarray(lons, float), self.np.asarray(lats, float))
        return self.np.asarray(x).tolist(), self.np.asarray(y).tolist()

    def xy_to_lonlat(self, xs: Sequence[float], ys: Sequence[float]) -> tuple[list[float], list[float]]:
        lon, lat = self._xy_to_ll.transform(self.np.asarray(xs, float), self.np.asarray(ys, float))
        return self.np.asarray(lon).tolist(), self.np.asarray(lat).tolist()

    def area(self, geoms: Sequence[Any]) -> list[float]:
        return self.shapely.area(self._arr(geoms)).tolist() if len(geoms) else []

    def rep_point(self, geoms: Sequence[Any]) -> list[tuple[float, float]]:
        if not len(geoms):
            return []
        pts = self.shapely.point_on_surface(self._arr(geoms))
        return list(zip(self.shapely.get_x(pts).tolist(), self.shapely.get_y(pts).tolist()))

    def bounds(self, geoms: Sequence[Any]) -> list[tuple[float, float, float, float]]:
        if not len(geoms):
            return []
        return [tuple(b) for b in self.shapely.bounds(self._arr(geoms)).tolist()]

    def to_wkt(self, g: Any) -> str:
        return self.shapely.to_wkt(g, rounding_precision=3, trim=True, output_dimension=2)

    def from_wkt(self, wkts: Sequence[str]) -> list[Any]:
        return list(self.shapely.from_wkt(self._arr(wkts))) if len(wkts) else []

    def union(self, geoms: Sequence[Any]) -> Any:
        return self.shapely.union_all(self._arr(geoms))

    def clip_to_circle(self, g: Any, cx: float, cy: float, r: float) -> Any:
        """다각형 g에서 (cx, cy) 반경 r 안쪽만 남긴다(원은 64각형). 겹치는 데가 없으면 None."""
        circle = self.shapely.buffer(self.shapely.points(cx, cy), r, quad_segs=16)
        out = self.shapely.intersection(g, circle)
        if out is None or out.is_empty:
            return None
        if out.geom_type not in ("Polygon", "MultiPolygon"):
            parts = [p for p in self.shapely.get_parts(out) if p.geom_type in ("Polygon", "MultiPolygon")]
            if not parts:
                return None
            out = self.shapely.union_all(self._arr(parts))
        return out

    def make_valid_polygonal(self, geoms: Sequence[Any]) -> list[Any]:
        if not len(geoms):
            return []
        fixed = self.shapely.make_valid(self._arr(geoms))
        out: list[Any] = []
        for g in fixed:
            if g is None or g.is_empty:
                out.append(None)
            elif g.geom_type in ("Polygon", "MultiPolygon"):
                out.append(g)
            else:
                parts = [p for p in self.shapely.get_parts(g) if p.geom_type in ("Polygon", "MultiPolygon")]
                out.append(self.shapely.union_all(self._arr(parts)) if parts else None)
        return out

    # ---- 쌍 연산
    def _expanded_boxes(self, arr: Any, d: float) -> Any:
        b = self.shapely.bounds(arr)
        return self.shapely.box(b[:, 0] - d, b[:, 1] - d, b[:, 2] + d, b[:, 3] + d)

    def pairs_within(self, a: Sequence[Any], b: Sequence[Any], dist: float) -> list[tuple[int, int, float]]:
        """a[i]와 b[j]의 최단거리가 dist 이하인 쌍. (i, j, 거리) 정렬 목록."""
        if not len(a) or not len(b):
            return []
        A, B = self._arr(a), self._arr(b)
        tree = self.shapely.STRtree(B)
        ai, bj = tree.query(self._expanded_boxes(A, dist), predicate="intersects")
        if not len(ai):
            return []
        d = self.shapely.distance(A[ai], B[bj])
        keep = d <= dist
        return sorted(zip(ai[keep].tolist(), bj[keep].tolist(), d[keep].tolist()))

    def distances(self, a: Sequence[Any], b: Sequence[Any]) -> list[float]:
        if not len(a):
            return []
        return self.shapely.distance(self._arr(a), self._arr(b)).tolist()

    def point_in_which(self, polys: Sequence[Any], xs: Sequence[float], ys: Sequence[float]) -> list[int | None]:
        if not len(xs):
            return []
        if not len(polys):
            return [None] * len(xs)
        tree = self.shapely.STRtree(self._arr(polys))
        pi, gj = tree.query(self.shapely.points(self.np.asarray(xs, float), self.np.asarray(ys, float)),
                            predicate="intersects")
        best: dict[int, int] = {}
        for i, j in zip(pi.tolist(), gj.tolist()):
            if i not in best or j < best[i]:
                best[i] = j
        return [best.get(i) for i in range(len(xs))]

    def overlay_areas(self, parcels: Sequence[Any], zones: Sequence[Any], min_area: float) -> list[tuple[int, int, float]]:
        """필지 i와 구역 j가 겹친 면적(min_area 이상만)."""
        if not len(parcels) or not len(zones):
            return []
        P, Z = self._arr(parcels), self._arr(zones)
        self.shapely.prepare(Z)
        tree = self.shapely.STRtree(Z)
        pi, zj = tree.query(P, predicate="intersects")
        if not len(pi):
            return []
        full = self.shapely.contains_properly(Z[zj], P[pi])
        areas = self.np.zeros(len(pi))
        areas[full] = self.shapely.area(P[pi[full]])
        part = self.np.flatnonzero(~full)
        if len(part):
            try:
                areas[part] = self.shapely.area(self.shapely.intersection(P[pi[part]], Z[zj[part]]))
            except Exception:  # noqa: BLE001 - 위상 오류가 난 쌍만 따로 고쳐서 다시 계산
                for k in part.tolist():
                    try:
                        areas[k] = self.shapely.intersection(P[pi[k]], Z[zj[k]]).area
                    except Exception:  # noqa: BLE001
                        a, z = self.shapely.make_valid(P[pi[k]]), self.shapely.make_valid(Z[zj[k]])
                        areas[k] = self.shapely.intersection(a, z).area
        keep = areas >= min_area
        return sorted(zip(pi[keep].tolist(), zj[keep].tolist(), areas[keep].tolist()))

    def touch_pairs(self, geoms: Sequence[Any], tol: float) -> list[tuple[int, int]]:
        if len(geoms) < 2:
            return []
        G = self._arr(geoms)
        tree = self.shapely.STRtree(G)
        i, j = tree.query(self._expanded_boxes(G, tol), predicate="intersects")
        m = i < j
        i, j = i[m], j[m]
        if not len(i):
            return []
        d = self.shapely.distance(G[i], G[j])
        keep = d <= tol
        return sorted(zip(i[keep].tolist(), j[keep].tolist()))


# ======================================================================== 순수 파이썬(테스트용)

def _geojson_crs(data: dict[str, Any]) -> str:
    name = (((data.get("crs") or {}).get("properties") or {}).get("name") or "")
    m = re.search(r"EPSG::?(\d+)", name)
    return f"EPSG:{m.group(1)}" if m else "EPSG:4326"


def _num(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".")


class PureBackend:
    name = "pure"

    def read(self, path: Path, encoding: str | None = None, crs: Any = None, where: str | None = None,
             limit: int | None = None) -> Layer:
        path = Path(path)
        if path.suffix.lower() not in (".geojson", ".json"):
            raise StepError(
                f"{path.name}: geopandas·shapely·pyproj가 없어 이 형식을 읽을 수 없어요.\n"
                "  pip install -r requirements-build.txt 로 설치한 뒤 다시 실행하세요."
            )
        data = json.loads(path.read_text(encoding=encoding or "utf-8"))
        src = f"EPSG:{int(crs)}" if crs is not None and str(crs).isdigit() else (str(crs) if crs else _geojson_crs(data))
        if src not in ("EPSG:5186", "EPSG:4326"):
            raise StepError(f"{path.name}: 테스트용 백엔드는 EPSG:5186·4326만 다뤄요({src}).")

        def conv(x: float, y: float) -> tuple[float, float]:
            return (x, y) if src == "EPSG:5186" else tm.forward(x, y)

        props, geoms = [], []
        for f in data.get("features", [])[: limit or None]:
            g = f.get("geometry")
            if not g:
                continue
            props.append(dict(f.get("properties") or {}))
            geoms.append(self._from_geojson(g, conv))
        return Layer(props, geoms, src)

    @staticmethod
    def _from_geojson(g: dict[str, Any], conv: Any) -> Any:
        t, c = g["type"], g["coordinates"]
        if t == "Point":
            return conv(c[0], c[1])
        if t == "Polygon":
            return [[[conv(x, y) for x, y, *_ in ring] for ring in c]]
        if t == "MultiPolygon":
            return [[[conv(x, y) for x, y, *_ in ring] for ring in poly] for poly in c]
        raise StepError(f"지원하지 않는 도형: {t}")

    @staticmethod
    def _is_point(g: Any) -> bool:
        return isinstance(g, tuple)

    def points(self, xs: Sequence[float], ys: Sequence[float]) -> list[Any]:
        return [(float(x), float(y)) for x, y in zip(xs, ys)]

    def lonlat_to_xy(self, lons: Sequence[float], lats: Sequence[float]) -> tuple[list[float], list[float]]:
        pts = [tm.forward(lo, la) for lo, la in zip(lons, lats)]
        return [p[0] for p in pts], [p[1] for p in pts]

    def xy_to_lonlat(self, xs: Sequence[float], ys: Sequence[float]) -> tuple[list[float], list[float]]:
        pts = [tm.inverse(x, y) for x, y in zip(xs, ys)]
        return [p[0] for p in pts], [p[1] for p in pts]

    def area(self, geoms: Sequence[Any]) -> list[float]:
        return [0.0 if self._is_point(g) else pg.area(g) for g in geoms]

    def rep_point(self, geoms: Sequence[Any]) -> list[tuple[float, float]]:
        return [g if self._is_point(g) else pg.centroid(g) for g in geoms]

    def bounds(self, geoms: Sequence[Any]) -> list[tuple[float, float, float, float]]:
        out = []
        for g in geoms:
            if self._is_point(g):
                out.append((g[0], g[1], g[0], g[1]))
                continue
            xs = [x for poly in g for ring in poly for x, _ in ring]
            ys = [y for poly in g for ring in poly for _, y in ring]
            out.append((min(xs), min(ys), max(xs), max(ys)))
        return out

    def to_wkt(self, g: Any) -> str:
        if self._is_point(g):
            return f"POINT ({_num(g[0])} {_num(g[1])})"
        return pg.to_wkt(g)

    def from_wkt(self, wkts: Sequence[str]) -> list[Any]:
        out = []
        for w in wkts:
            if w.strip().upper().startswith("POINT"):
                xs = re.findall(r"-?\d+(?:\.\d+)?", w)
                out.append((float(xs[0]), float(xs[1])))
            else:
                out.append(pg.parse_wkt(w))
        return out

    def union(self, geoms: Sequence[Any]) -> Any:
        return [poly for g in geoms for poly in g]

    def clip_to_circle(self, g: Any, cx: float, cy: float, r: float) -> Any:
        """다각형 g에서 (cx, cy) 반경 r 안쪽만 남긴다(원은 64각형, 볼록 다각형 자르기). 겹치는 데가 없으면 None."""
        n = 64
        circle = [(cx + r * math.cos(2 * math.pi * k / n), cy + r * math.sin(2 * math.pi * k / n)) for k in range(n)]
        out = []
        for poly in g:
            outer = self._clip(poly[0], circle)
            if len(outer) < 3 or abs(pg.ring_signed_area(outer + outer[:1])) <= 0.0:
                continue
            rings = [outer + outer[:1]]
            for hole in poly[1:]:
                h = self._clip(hole, circle)
                if len(h) >= 3:
                    rings.append(h + h[:1])
            out.append(rings)
        return out or None

    def make_valid_polygonal(self, geoms: Sequence[Any]) -> list[Any]:
        return [None if self._is_point(g) else g for g in geoms]

    def _dist(self, a: Any, b: Any) -> float:
        pa, pb = self._is_point(a), self._is_point(b)
        if pa and pb:
            return math.hypot(a[0] - b[0], a[1] - b[1])
        if pa:
            return pg.point_distance(a, b)
        if pb:
            return pg.point_distance(b, a)
        return pg.polygon_distance(a, b)

    def pairs_within(self, a: Sequence[Any], b: Sequence[Any], dist: float) -> list[tuple[int, int, float]]:
        ba, bb = self.bounds(a), self.bounds(b)
        out = []
        for i, (x0, y0, x1, y1) in enumerate(ba):
            for j, (u0, v0, u1, v1) in enumerate(bb):
                gap = math.hypot(max(0.0, u0 - x1, x0 - u1), max(0.0, v0 - y1, y0 - v1))
                if gap > dist:
                    continue
                d = self._dist(a[i], b[j])
                if d <= dist:
                    out.append((i, j, d))
        return sorted(out)

    def distances(self, a: Sequence[Any], b: Sequence[Any]) -> list[float]:
        return [self._dist(x, y) for x, y in zip(a, b)]

    def point_in_which(self, polys: Sequence[Any], xs: Sequence[float], ys: Sequence[float]) -> list[int | None]:
        out: list[int | None] = []
        for x, y in zip(xs, ys):
            hit = None
            for j, g in enumerate(polys):
                if not self._is_point(g) and (pg.point_in((x, y), g) or pg.point_distance((x, y), g) == 0.0):
                    hit = j
                    break
            out.append(hit)
        return out

    @staticmethod
    def _convex_ccw(ring: list[tuple[float, float]]) -> list[tuple[float, float]] | None:
        pts = ring[:-1] if ring[0] == ring[-1] else ring
        if pg.ring_signed_area(pts + [pts[0]]) < 0:
            pts = pts[::-1]
        n = len(pts)
        for k in range(n):
            (ax, ay), (bx, by), (cx, cy) = pts[k], pts[(k + 1) % n], pts[(k + 2) % n]
            if (bx - ax) * (cy - by) - (by - ay) * (cx - bx) < -1e-9:
                return None
        return pts

    @staticmethod
    def _clip(subject: list[tuple[float, float]], clip: list[tuple[float, float]]) -> list[tuple[float, float]]:
        def inside(p, a, b):
            return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) >= 0

        def cross(p, q, a, b):
            x1, y1, x2, y2 = p[0], p[1], q[0], q[1]
            x3, y3, x4, y4 = a[0], a[1], b[0], b[1]
            den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
            t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
            return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))

        out = subject[:-1] if subject[0] == subject[-1] else list(subject)
        for k in range(len(clip)):
            a, b = clip[k], clip[(k + 1) % len(clip)]
            inp, out = out, []
            if not inp:
                break
            s = inp[-1]
            for e in inp:
                if inside(e, a, b):
                    if not inside(s, a, b):
                        out.append(cross(s, e, a, b))
                    out.append(e)
                elif inside(s, a, b):
                    out.append(cross(s, e, a, b))
                s = e
        return out

    def overlay_areas(self, parcels: Sequence[Any], zones: Sequence[Any], min_area: float) -> list[tuple[int, int, float]]:
        bp, bz = self.bounds(parcels), self.bounds(zones)
        out = []
        for i, (x0, y0, x1, y1) in enumerate(bp):
            for j, (u0, v0, u1, v1) in enumerate(bz):
                if u0 >= x1 or u1 <= x0 or v0 >= y1 or v1 <= y0:
                    continue
                total = 0.0
                for zpoly in zones[j]:
                    if len(zpoly) > 1:
                        raise StepError("테스트용 백엔드는 구멍 있는 구역 다각형을 다루지 않아요.")
                    clip = self._convex_ccw(zpoly[0])
                    if clip is None:
                        raise StepError("테스트용 백엔드는 볼록 다각형 겹침만 계산해요. 실제 빌드는 shapely를 쓰세요.")
                    for ppoly in parcels[i]:
                        outer = self._clip(ppoly[0], clip)
                        a = abs(pg.ring_signed_area(outer + outer[:1])) if len(outer) >= 3 else 0.0
                        for hole in ppoly[1:]:
                            h = self._clip(hole, clip)
                            a -= abs(pg.ring_signed_area(h + h[:1])) if len(h) >= 3 else 0.0
                        total += a
                if total >= min_area:
                    out.append((i, j, total))
        return sorted(out)

    def touch_pairs(self, geoms: Sequence[Any], tol: float) -> list[tuple[int, int]]:
        return [(i, j) for i, j, _ in self.pairs_within(geoms, geoms, tol) if i < j]
