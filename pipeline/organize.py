"""다운로드 폴더 → raw/ 정리(개발 PC에서 원천 파일을 받은 뒤 한 번).

    python -m pipeline.organize --src "%USERPROFILE%\\Downloads"
    python -m pipeline.organize --src ... --dry-run      # 무엇을 어디에 둘지만 보기

포털에서 받은 이름 그대로 파일을 찾아 raw/<데이터>/ 에 둔다.
- zip은 필요한 파일만 꺼내 평평하게 푼다(국내 zip의 cp949 파일 이름, zip 안의 zip 한 단계까지).
- 연속지적도가 구별 파일로 나뉘어 있으면 대상 3개 구와 이웃 구 파일만 꺼낸다.
- 큰 CSV는 같은 드라이브면 하드 링크(추가 용량 없음), 아니면 복사한다. 원본은 건드리지 않는다.
- 같은 파일을 두 번 받아 '(1)'이 붙은 사본이 있으면 가장 최근 것 하나만 쓴다.
- raw/datasets.csv의 빈 칸(기준일·받은 날·출처)만 채운다. 사람이 적은 값은 그대로 둔다.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fnmatch
import importlib
import io
import os
import re
import shutil
import sys
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

from . import config
from .util import Ctx, open_table, safe_console, write_csv

SHP_PARTS = (".shp", ".shx", ".dbf", ".prj", ".cpg")
PARTIAL = (".crdownload", ".part", ".tmp", ".download")
DUP_SUFFIX = re.compile(r"\s*\(\d+\)$")
SEOUL_SGG = re.compile(r"(?<!\d)(11\d{3})(?!\d)")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
YM_RE = re.compile(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(?:([0-3]\d))?(?!\d)")
BIG_ZIP = 1 << 30  # 내용으로 연속지적도를 찾을 때 이보다 큰 zip은 열어 보지 않는다
INNER_ZIP_MAX = 400 << 20


@dataclass(frozen=True)
class Source:
    ds: str
    label: str
    patterns: tuple[str, ...]
    keep: tuple[str, ...]
    url: str
    required: bool = True

    @property
    def is_shp(self) -> bool:
        return self.keep == SHP_PARTS


SOURCES = (
    Source("D1_zoning", "용도지역(UQ111)", ("*UQ111*",), SHP_PARTS,
           "https://data.seoul.go.kr/dataList/OA-21136/F/1/datasetView.do"),
    Source("D2_plan", "지구단위계획구역(UQ161)", ("*UQ161*",), SHP_PARTS,
           "https://data.seoul.go.kr/dataList/OA-21161/F/1/datasetView.do", required=False),
    Source("D3_building", "건축물대장 표제부·층별개요·지역지구구역",
           ("서울시 건축물대장 표제부*.csv", "서울시 건축물대장 층별개요*.csv", "서울시 건축물대장 지역지구구역*.csv"),
           (".csv",), "https://data.seoul.go.kr/dataList/OA-22424/S/1/datasetView.do"),
    Source("D4_parcel", "연속지적도(V-World)", ("AL_D002_*", "*LSMD_CONT_LDREG*", "*CONT_LDREG*", "*연속지적*"), SHP_PARTS,
           "https://www.vworld.kr/dtmk/dtmk_ntads_s002.do?dsId=23"),
    Source("D5_school", "전국초중등학교위치표준데이터", ("전국초중등학교위치표준데이터*.csv",), (".csv",),
           "https://www.data.go.kr/data/15021148/standard.do"),
    Source("D6_kinder", "서울시 유치원 일반현황(구별)", ("서울시 *유치원 일반현황*.csv",), (".csv",),
           "https://data.seoul.go.kr/dataList/OA-20582/S/1/datasetView.do", required=False),
    Source("ref", "법정동코드 전체자료", ("법정동코드 전체자료*",), (".txt", ".csv"), "https://www.code.go.kr", required=False),
)

# 포털 화면에서 확인한 기준일(파일 이름의 연월이 같을 때만 쓴다). 다르면 그달 1일을 넣고 고치라고 알린다.
KNOWN_DATES = {
    ("D1_zoning", "202609"): "2026-09-11",
    ("D2_plan", "202609"): "2026-09-11",
    ("D4_parcel", "202611"): "2026-11-08",
}
KINDER_DATE = ("20262", "2026-11-02")  # (공시차수, 서울 열린데이터광장 갱신일)
DATE_COLUMNS = ("데이터수집일", "데이터기준일자", "기준일자", "데이터기준일")


@dataclass
class Placed:
    source: Source
    inputs: list[Path] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def zip_member_name(info: zipfile.ZipInfo) -> str:
    """zip 안 파일 이름. UTF-8 표시가 없으면 국내 zip 관례대로 cp949로 다시 읽는다."""
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("cp949")
        except UnicodeError:
            pass
    return nfc(PurePosixPath(name.replace("\\", "/")).name)


def dup_key(p: Path) -> str:
    stem = p.stem if p.is_file() else p.name
    return nfc(DUP_SUFFIX.sub("", stem)).lower()


def candidates(src: Path, s: Source) -> list[Path]:
    """패턴에 맞는 파일·폴더. '(1)' 사본·같은 이름의 zip과 푼 폴더는 가장 최근 것 하나만."""
    chosen: dict[str, Path] = {}
    for p in sorted(src.iterdir(), key=lambda q: q.name):
        name = nfc(p.name)
        if name.lower().endswith(PARTIAL):
            continue
        if not any(fnmatch.fnmatch(name.lower(), pat.lower()) for pat in s.patterns):
            continue
        suf = p.suffix.lower()
        if p.is_file() and suf not in s.keep + (".zip",):
            continue
        if s.is_shp and p.is_file() and suf not in (".zip", ".shp"):
            continue
        key = dup_key(p)
        old = chosen.get(key)
        if old is None or (p.stat().st_mtime, p.name) > (old.stat().st_mtime, old.name):
            chosen[key] = p
    return sorted(chosen.values(), key=lambda q: q.name)


def _dbf_fields(head: bytes) -> list[str]:
    out = []
    for off in range(32, len(head) - 31, 32):
        if head[off] == 0x0D:
            break
        out.append(head[off:off + 11].split(b"\x00")[0].decode("ascii", "replace").upper())
    return out


def _zip_has_pnu(zf: zipfile.ZipFile, depth: int = 0) -> bool:
    for info in zf.infolist():
        base = zip_member_name(info).lower()
        if base.endswith(".dbf"):
            with zf.open(info) as fh:
                if "PNU" in _dbf_fields(fh.read(4096)):
                    return True
        elif base.endswith(".zip") and depth == 0 and info.file_size <= INNER_ZIP_MAX:
            with zipfile.ZipFile(io.BytesIO(zf.read(info))) as inner:
                if _zip_has_pnu(inner, 1):
                    return True
            return False  # 구별 zip이 여러 개면 첫 번째만 봐도 충분하다
    return False


def find_parcel_zip(src: Path) -> list[Path]:
    """이름으로 못 찾을 때: zip 안에 PNU 열이 있는 SHP가 있으면 연속지적도로 본다."""
    found = []
    for p in sorted(src.iterdir(), key=lambda q: q.name):
        if not (p.is_file() and p.suffix.lower() == ".zip") or p.stat().st_size > BIG_ZIP:
            continue
        try:
            with zipfile.ZipFile(p) as zf:
                if _zip_has_pnu(zf):
                    found.append(p)
        except (zipfile.BadZipFile, OSError):
            continue
    return found


def sgg_filter(base: str) -> bool:
    """구별로 나뉜 연속지적도면 대상·이웃 구 파일만 받는다(서울 전체 파일 '11000'은 그대로)."""
    m = SEOUL_SGG.search(base)
    if not m or m.group(1) == "11000":
        return True
    return m.group(1) in config.IN_SCOPE or m.group(1) in config.NEIGHBORS


def _write_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, out: Path) -> None:
    tmp = out.with_name(out.name + ".part")
    with zf.open(info) as r, tmp.open("wb") as w:
        shutil.copyfileobj(r, w, 1 << 20)
    os.replace(tmp, out)


def extract_zip(zf: zipfile.ZipFile, dest: Path, keep: tuple[str, ...], accept: Callable[[str], bool],
                dry: bool, depth: int = 0) -> tuple[list[str], int]:
    """필요한 확장자만 dest에 평평하게 꺼낸다. (꺼낸 파일 이름, 걸러 낸 수)"""
    out: list[str] = []
    skipped = 0
    for info in sorted(zf.infolist(), key=lambda i: zip_member_name(i)):
        if info.is_dir():
            continue
        base = zip_member_name(info)
        suf = Path(base).suffix.lower()
        if suf == ".zip" and depth == 0:
            if not accept(base):
                skipped += 1
                continue
            with zipfile.ZipFile(io.BytesIO(zf.read(info))) as inner:
                got, sk = extract_zip(inner, dest, keep, accept, dry, depth + 1)
            out += got
            skipped += sk
            continue
        if suf not in keep or not base or base.startswith("."):
            continue
        if not accept(base):
            skipped += 1
            continue
        target = dest / base
        if not dry and not (target.exists() and target.stat().st_size == info.file_size):
            dest.mkdir(parents=True, exist_ok=True)
            _write_member(zf, info, target)
        out.append(base)
    return out, skipped


def place_file(src: Path, dst: Path, dry: bool) -> str:
    """하드 링크(같은 드라이브) → 안 되면 복사. 크기가 같은 파일이 이미 있으면 그대로 둔다."""
    if dst.exists() and dst.stat().st_size == src.stat().st_size:
        return "그대로"
    if dry:
        return "예정"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
        return "링크"
    except OSError:
        shutil.copy2(src, dst)
        return "복사"


def place_source(s: Source, inputs: list[Path], raw: Path, dry: bool) -> Placed:
    res = Placed(s, inputs)
    dest = raw / s.ds
    accept = sgg_filter if s.ds == "D4_parcel" else (lambda _b: True)
    for p in inputs:
        if p.is_dir():
            for f in sorted(p.rglob("*"), key=lambda q: str(q)):
                if f.is_file() and f.suffix.lower() in s.keep and accept(nfc(f.name)):
                    how = place_file(f, dest / nfc(f.name), dry)
                    res.outputs.append(f"{nfc(f.name)}({how})")
        elif p.suffix.lower() == ".zip":
            with zipfile.ZipFile(p) as zf:
                got, skipped = extract_zip(zf, dest, s.keep, accept, dry)
            res.outputs += got
            if skipped:
                res.notes.append(f"대상·이웃 구가 아닌 구별 파일 {skipped}개는 꺼내지 않음")
        elif s.is_shp and p.suffix.lower() == ".shp":
            for part in SHP_PARTS:
                f = p.with_suffix(part)
                if f.exists():
                    res.outputs.append(f"{nfc(f.name)}({place_file(f, dest / nfc(f.name), dry)})")
        else:
            res.outputs.append(f"{nfc(p.name)}({place_file(p, dest / nfc(p.name), dry)})")
    if s.is_shp and not any(o.lower().split("(")[0].endswith(".shp") for o in res.outputs):
        res.notes.append("SHP 파일을 찾지 못했어요(zip 안을 확인하세요)")
    return res


def _norm_date(v: str) -> str:
    v = v.strip()[:10]
    if re.fullmatch(r"\d{8}", v):
        v = f"{v[:4]}-{v[4:6]}-{v[6:]}"
    v = v.replace(".", "-").replace("/", "-")
    return v if DATE_RE.match(v) else ""


def max_date_in_table(path: Path) -> str:
    """'데이터수집일'·'데이터기준일자' 같은 열의 가장 늦은 날짜(없으면 빈 문자열)."""
    header, rows = open_table(path, {})
    idx = next((i for i, h in enumerate(header) if h.strip() in DATE_COLUMNS), None)
    if idx is None:
        for _ in rows:
            break
        return ""
    best = ""
    for r in rows:
        d = _norm_date(r[idx]) if idx < len(r) else ""
        if d > best:
            best = d
    return best


def _file_date(p: Path) -> str:
    return dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d")


def reference_date(res: Placed, raw: Path, rules: Path) -> tuple[str, str]:
    """(기준일, 메모). 데이터 안의 날짜 → 포털에서 확인한 날짜 → 파일 이름의 연월 순으로 정한다."""
    ds = res.source.ds
    names = " ".join(nfc(p.name) for p in res.inputs)
    if ds in ("D3_building", "D5_school"):
        files = [raw / ds / nfc(p.name) for p in res.inputs]
        files = [f for f in files if f.exists()] or [p for p in res.inputs if p.is_file()]
        main = [f for f in files if "표제부" in f.name] or files
        best = max((max_date_in_table(f) for f in main), default="")
        if best:
            return best, f"{main[0].name}의 날짜 열 최댓값"
    if ds == "D6_kinder":
        for p in res.inputs:
            header, rows = open_table(p, {})
            if "공시차수" in header:
                i = header.index("공시차수")
                first = next(iter(rows), [])
                if len(first) > i and first[i].strip() == KINDER_DATE[0]:
                    return KINDER_DATE[1], f"공시차수 {KINDER_DATE[0]} — 서울 열린데이터광장 갱신일"
        return "", "공시차수가 달라요. 포털에 적힌 기준일을 datasets.csv에 직접 적어 주세요"
    m = YM_RE.search(names)
    if m:
        ym = m.group(1) + m.group(2)
        if m.group(3):
            day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            if _norm_date(day):
                return day, "파일 이름의 날짜"
        known = KNOWN_DATES.get((ds, ym))
        if known:
            return known, "포털 화면에서 확인한 기준일"
        return f"{m.group(1)}-{m.group(2)}-01", "파일 이름의 연월만 알아 1일로 넣음 — 포털의 기준일로 고쳐 주세요"
    return "", "기준일을 알 수 없어요 — datasets.csv에 직접 적어 주세요"


def rules_date(rules: Path) -> str:
    best = ""
    f = rules / "zoning_rule.csv"
    if f.exists():
        with f.open(encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                d = _norm_date(r.get("verified_at") or "")
                if d > best:
                    best = d
    return best or dt.date.today().isoformat()


def update_manifest(raw: Path, fills: dict[str, dict[str, str]], dry: bool) -> list[str]:
    path = raw / "datasets.csv"
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fields = list(reader.fieldnames or [])
        rows = [dict(r) for r in reader]
    changed = []
    for r in rows:
        for k, v in fills.get((r.get("dataset_id") or "").strip(), {}).items():
            if v and not (r.get(k) or "").strip():
                r[k] = v
                changed.append(f"{r['dataset_id']}.{k} = {v}")
    if changed and not dry:
        write_csv(path, fields, [[r.get(k, "") for k in fields] for r in rows])
    return changed


def stray_files(raw: Path, placed: list[Placed]) -> list[str]:
    """이번에 넣지 않았는데 raw/<데이터>/ 에 남아 있는 파일(예전 시험 파일이 섞이면 결과가 달라진다)."""
    out = []
    for res in placed:
        if res.source.ds == "ref" or not res.outputs:
            continue
        mine = {o.split("(")[0] for o in res.outputs}
        folder = raw / res.source.ds
        for f in sorted(folder.glob("*")) if folder.exists() else []:
            if f.is_file() and nfc(f.name) not in mine and f.name not in ("plan_rules.csv", "README.txt"):
                out.append(str(f.relative_to(raw)))
    return out


def organize(src: Path, raw: Path, rules: Path, d4: Path | None = None, dry: bool = False,
             say: Callable[[str], None] = print) -> dict[str, object]:
    if not src.is_dir():
        raise SystemExit(f"폴더가 없어요: {src}")
    scope = importlib.import_module("pipeline.00_scope")
    if not (raw / "datasets.csv").exists() and not dry:
        scope.init_raw(Ctx(raw=raw, rules=rules))
    partial = sorted(nfc(p.name) for p in src.iterdir() if p.name.lower().endswith(PARTIAL))
    placed: list[Placed] = []
    missing: list[str] = []
    for s in SOURCES:
        inputs = [d4] if (s.ds == "D4_parcel" and d4) else candidates(src, s)
        if s.ds == "D4_parcel" and not inputs:
            inputs = find_parcel_zip(src)
        if not inputs:
            if s.required:
                missing.append(s.ds)
            say(f"- {s.ds} {s.label}: 못 찾음{'' if s.required else ' (선택)'}")
            continue
        res = place_source(s, inputs, raw, dry)
        placed.append(res)
        shown = ", ".join(res.outputs[:6]) + (f" 외 {len(res.outputs) - 6}개" if len(res.outputs) > 6 else "")
        say(f"- {s.ds} {s.label}: {', '.join(nfc(p.name) for p in inputs)} → raw/{s.ds}/ {shown}")
        for n in res.notes:
            say(f"    · {n}")
        if s.is_shp and any("SHP 파일을 찾지" in n for n in res.notes) and s.required:
            missing.append(s.ds)

    fills: dict[str, dict[str, str]] = {}
    for res in placed:
        if res.source.ds == "ref":
            continue
        ref, why = reference_date(res, raw, rules)
        newest = max(res.inputs, key=lambda p: p.stat().st_mtime)
        fills[res.source.ds] = {"reference_date": ref, "downloaded_at": _file_date(newest), "source_url": res.source.url}
        say(f"  {res.source.ds} 기준일 {ref or '?'} ({why})")
    fills["D8_rules"] = {"reference_date": rules_date(rules), "source_url": "data/rules"}
    changed = update_manifest(raw, fills, dry) if (raw / "datasets.csv").exists() else []
    if changed:
        say("datasets.csv 빈 칸 채움: " + "; ".join(changed))
    stray = stray_files(raw, placed)
    if stray:
        say("주의: 이번에 넣지 않은 파일이 raw/에 남아 있어요(필요 없으면 지우세요): " + ", ".join(stray[:10]))
    if partial:
        say("아직 받는 중인 파일이 있어요(끝난 뒤 다시 실행하세요): " + ", ".join(partial))
    return {"placed": {r.source.ds: r.outputs for r in placed}, "missing": missing, "partial": partial, "stray": stray}


def main(argv: list[str] | None = None) -> int:
    safe_console()
    p = argparse.ArgumentParser(prog="python -m pipeline.organize", description="다운로드 폴더의 원천 파일을 raw/에 정리")
    p.add_argument("--src", type=Path, default=Path.home() / "Downloads", help="포털에서 받은 파일이 있는 폴더")
    p.add_argument("--raw", type=Path, default=config.RAW_DIR)
    p.add_argument("--rules", type=Path, default=config.RULES_DIR)
    p.add_argument("--d4", type=Path, default=None, help="연속지적도 zip·폴더를 직접 지정")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    result = organize(a.src, a.raw, a.rules, a.d4, a.dry_run)
    if result["missing"]:
        print("필수 원천이 아직 없어요: " + ", ".join(result["missing"]), file=sys.stderr)
        return 2
    print("정리 끝" + (" (미리 보기)" if a.dry_run else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
