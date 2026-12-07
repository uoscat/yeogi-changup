"""scripts/pack_db.py가 나눈 조각을 이어 DB를 되살린다(서버 이미지를 만들 때 Dockerfile이 부른다).

    python scripts/unpack_db.py data/db_parts data/startup_check_v1.sqlite

조각 하나라도, 이은 압축본이나 되살린 DB의 SHA-256이 MANIFEST.json과 다르면 멈춘다(이미지 빌드 실패).
표준 라이브러리만 쓴다.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("사용법: python scripts/unpack_db.py <조각 폴더> <DB 경로>")
        return 2
    parts_dir, target = Path(argv[1]), Path(argv[2])
    manifest = json.loads((parts_dir / "MANIFEST.json").read_text(encoding="utf-8"))
    buf = io.BytesIO()
    for part in manifest["parts"]:
        piece = (parts_dir / part["name"]).read_bytes()
        if len(piece) != part["bytes"] or hashlib.sha256(piece).hexdigest() != part["sha256"]:
            print(f"조각이 손상됐어요: {part['name']}")
            return 1
        buf.write(piece)
    data = buf.getvalue()
    if hashlib.sha256(data).hexdigest() != manifest["gz_sha256"]:
        print("이어 붙인 압축본의 SHA-256이 다릅니다")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    db_sha = hashlib.sha256()
    tmp = target.with_suffix(target.suffix + ".part")
    with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz, tmp.open("wb") as f:
        for chunk in iter(lambda: gz.read(1 << 20), b""):
            db_sha.update(chunk)
            f.write(chunk)
    if db_sha.hexdigest() != manifest["db_sha256"] or tmp.stat().st_size != manifest["db_bytes"]:
        tmp.unlink()
        print("되살린 DB의 SHA-256·크기가 MANIFEST와 다릅니다")
        return 1
    tmp.replace(target)
    print(f"{target}: {manifest['db_bytes'] / 1e6:.1f}MB, SHA-256 {manifest['db_sha256'][:16]}… 확인")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
