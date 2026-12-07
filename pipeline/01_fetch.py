"""01 원천 보관: raw/<dataset_id>/ 파일의 행 수·sha256과 datasets.csv의 기준일을 dataset_version에 적는다.

다운로드 자체는 사람이 한다(포털 로그인·약관 동의가 필요한 곳이 있어서). 이 단계는 '무엇을 언제 받았는지'를 고정한다.
"""
from __future__ import annotations

import csv
import json
import re
import struct
from pathlib import Path

from . import config
from .util import Ctx, StepError, connect, sha256_files, set_metric

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SKIP_NAMES = {"README.txt", "gates_template.csv", ".DS_Store", "Thumbs.db"}


def _row_count(p: Path) -> int:
    suf = p.suffix.lower()
    if suf in (".csv", ".txt"):
        with p.open("rb") as f:
            n = sum(chunk.count(b"\n") for chunk in iter(lambda: f.read(1 << 20), b""))
        return max(0, n - 1)
    if suf == ".dbf":
        with p.open("rb") as f:
            head = f.read(8)
        return struct.unpack("<I", head[4:8])[0] if len(head) == 8 else 0
    if suf in (".geojson", ".json") and p.stat().st_size < 300 << 20:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return len(data.get("features", [])) if isinstance(data, dict) else 0
        except (json.JSONDecodeError, UnicodeDecodeError):
            return 0
    return 0


def run(ctx: Ctx) -> None:
    manifest = ctx.raw / "datasets.csv"
    if not manifest.exists():
        raise StepError("raw/datasets.csv가 없어요. 먼저 python -m pipeline.run --init 으로 양식을 만드세요.")
    with manifest.open(encoding="utf-8-sig", newline="") as f:
        meta = {r["dataset_id"].strip(): {k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)}

    con = connect(ctx)
    problems: list[str] = []
    rows = []
    for ds_id, label, required in config.DATASETS:
        folder = ctx.rules if ds_id == "D8_rules" else ctx.raw / ds_id
        files = sorted(p for p in folder.rglob("*") if p.is_file() and p.name not in SKIP_NAMES
                       and not p.name.startswith(".")) if folder.exists() else []
        if ds_id == "D7_gate":
            files = [p for p in files if p.name == "gates_manual.csv"]
        if not files:
            if required:
                problems.append(f"{ds_id}({label}): {folder} 에 파일이 없어요.")
            else:
                ctx.say(f"  {ds_id}: 파일 없음(선택 자료라 건너뜀)")
            continue
        m = meta.get(ds_id, {})
        ref = m.get("reference_date", "")
        if not DATE_RE.match(ref):
            problems.append(f"{ds_id}: raw/datasets.csv의 reference_date(데이터 기준일, 예: 2026-11-28)를 적어 주세요.")
        downloaded = m.get("downloaded_at") or ref
        count = sum(_row_count(p) for p in files)
        rows.append((ds_id, m.get("name") or label, m.get("provider") or "-", m.get("source_url") or "-",
                     m.get("license") or "-", m.get("source_crs") or None, ref, downloaded, count,
                     sha256_files(files, folder)))
        ctx.say(f"  {ds_id}: 파일 {len(files)}개, 행 {count:,}, 기준일 {ref or '?'}")
    if problems:
        raise StepError("원천 데이터 확인이 필요해요:\n- " + "\n- ".join(problems))
    with con:
        con.execute("DELETE FROM dataset_version")
        con.executemany("INSERT INTO dataset_version VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
        set_metric(con, "datasets", [r[0] for r in rows])
    con.close()


if __name__ == "__main__":
    from .run import main_single

    main_single("01")
