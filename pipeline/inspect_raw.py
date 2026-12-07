"""raw/ 점검표: 파일마다 인코딩·구분자·헤더·첫 두 줄과, 파이프라인이 자동으로 연결한 열을 보여 준다.

빌드가 '열을 찾지 못했어요'로 멈췄을 때 이 표를 보면 raw/columns.json에 무엇을 적을지 바로 알 수 있다.
값이 길면 잘라서 보여 주고, 개인정보가 없는 공공데이터만 다룬다.
"""
from __future__ import annotations

from pathlib import Path

from . import columns as C
from .util import Ctx, StepError, detect_encoding, list_files, load_overrides, norm_header, open_table

TABLE = (".csv", ".txt", ".xlsx")
GEO = (".shp", ".gpkg", ".geojson", ".json")
SPECS = {
    "D3_building": (("표제부", C.TITLE), ("층별개요", C.FLOOR), ("지역지구구역", C.ZONE_LEDGER)),
    "D5_school": (("학교", C.SCHOOL),),
    "D6_kinder": (("유치원", C.KINDER),),
    "D7_gate": (("출입문", C.GATE),),
    "ref": (("법정동코드", C.BJDONG_REF),),
}


def _cut(v: object, n: int = 40) -> str:
    s = str(v)
    return s if len(s) <= n else s[: n - 1] + "…"


def _auto(header: list[str], spec: dict[str, tuple[str, ...]]) -> dict[str, str]:
    normed = [norm_header(h) for h in header]
    out = {}
    for fld, aliases in spec.items():
        for a in aliases:
            if norm_header(a) in normed:
                out[fld] = header[normed.index(norm_header(a))]
                break
    return out


def _table(lines: list[str], f: Path, folder: str, over: dict) -> None:
    header, rows = open_table(f, over)
    first = []
    for r in rows:
        first.append(r)
        if len(first) == 2:
            break
    enc = "xlsx" if f.suffix.lower() == ".xlsx" else detect_encoding(f)
    lines.append(f"  인코딩 {enc} · 열 {len(header)}개")
    lines.append(f"  헤더: {[_cut(h, 24) for h in header]}")
    for i, r in enumerate(first, 1):
        lines.append(f"  {i}행: {[_cut(v, 24) for v in r[:40]]}")
    specs = SPECS.get(folder, ())
    if folder == "D3_building":
        import importlib

        kind = importlib.import_module("pipeline.03_buildings").classify_file(header)
        label = {"title": "표제부", "floor": "층별개요", "zone": "지역지구구역"}.get(kind or "")
        lines.append(f"  종류 판단: {label or '알 수 없음(이 파일은 건너뜀 — 헤더를 확인하거나 columns.json의 headers로 지정)'}")
        specs = tuple(sp for sp in specs if sp[0] == label)
    for label, spec in specs:
        auto = _auto(header, spec)
        lines.append(f"  [{label}] 자동 연결: " + (", ".join(f"{k}←{v}" for k, v in auto.items()) or "없음"))


def _geo(lines: list[str], f: Path, ctx: Ctx) -> None:
    try:
        layer = ctx.backend.read(f, limit=5)
    except StepError as exc:
        lines.append(f"  (읽기 실패) {str(exc).splitlines()[0]}")
        return
    lines.append(f"  좌표계 {layer.source_crs} → EPSG:5186 · (앞 {len(layer.geoms)}개만 읽음)")
    if layer.props:
        keys = list(layer.props[0].keys())
        lines.append(f"  속성 열: {keys}")
        for i, pr in enumerate(layer.props[:2], 1):
            lines.append(f"  {i}행: {{{', '.join(f'{k}: {_cut(pr.get(k), 24)}' for k in keys[:12])}}}")


def inspect(ctx: Ctx) -> Path:
    if not ctx.raw.exists():
        raise StepError(f"{ctx.raw} 폴더가 없어요. 먼저 python -m pipeline.run --init")
    over = load_overrides(ctx.raw)
    lines = [f"raw 점검표: {ctx.raw.resolve()}", f"공간 백엔드: {ctx.backend.name}", ""]
    for folder in sorted(p.name for p in ctx.raw.iterdir() if p.is_dir()):
        files = list_files(ctx.raw / folder, TABLE + GEO)
        lines.append(f"## {folder} ({len(files)}개)")
        for f in files:
            lines.append(f"- {f.relative_to(ctx.raw)} ({f.stat().st_size / 1e6:.1f} MB)")
            try:
                if f.suffix.lower() in TABLE:
                    _table(lines, f, folder, over)
                else:
                    _geo(lines, f, ctx)
            except Exception as exc:  # noqa: BLE001 - 점검표는 끝까지 만든다
                lines.append(f"  (점검 실패) {type(exc).__name__}: {_cut(exc, 200)}")
        lines.append("")
    if over:
        lines.append(f"raw/columns.json: {over}")
    out = ctx.reports / "inspect.txt"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out
