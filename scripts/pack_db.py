"""실데이터 DB를 GitHub에 올릴 수 있게 gzip으로 압축해 24MB 조각으로 나눈다.

    python scripts/pack_db.py [DB 경로] [출력 폴더]
    (기본: data/startup_check_v1.sqlite → data/db_parts/)

GitHub는 파일 하나가 100MB를 넘으면 받지 않고, 웹에서 끌어다 올릴 때는 25MB까지만 받는다.
같은 DB면 언제나 같은 조각이 나온다(gzip 머리의 시각·파일 이름을 비워 둠). 조각과 원본의 SHA-256은
MANIFEST.json에 적고, 서버 이미지를 만들 때 scripts/unpack_db.py가 이 값으로 확인하며 되살린다.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PART_BYTES = 24 * 1024 * 1024


def main(argv: list[str]) -> int:
    src = Path(argv[1]) if len(argv) > 1 else ROOT / "data" / "startup_check_v1.sqlite"
    out = Path(argv[2]) if len(argv) > 2 else ROOT / "data" / "db_parts"
    if not src.exists():
        print(f"DB가 없어요: {src}")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    for old in sorted(out.glob(f"{src.name}.gz.*")):
        old.unlink()

    db_sha = hashlib.sha256()
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=buf, mtime=0) as gz, src.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            db_sha.update(chunk)
            gz.write(chunk)
    data = buf.getvalue()

    parts = []
    for i in range(0, len(data), PART_BYTES):
        piece = data[i:i + PART_BYTES]
        name = f"{src.name}.gz.{i // PART_BYTES:03d}"
        (out / name).write_bytes(piece)
        parts.append({"name": name, "bytes": len(piece), "sha256": hashlib.sha256(piece).hexdigest()})
    manifest = {
        "db": src.name,
        "db_bytes": src.stat().st_size,
        "db_sha256": db_sha.hexdigest(),
        "gz_bytes": len(data),
        "gz_sha256": hashlib.sha256(data).hexdigest(),
        "parts": parts,
    }
    (out / "MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{src.name}: {manifest['db_bytes'] / 1e6:.1f}MB → gzip {len(data) / 1e6:.1f}MB, 조각 {len(parts)}개 ({out})")
    print(f"DB SHA-256 {manifest['db_sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
