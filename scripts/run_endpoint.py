"""운영 엔드포인트(빌더에 배포한 Agent)에 시나리오 발화를 보내, 몇 번을 다시 보내도 같은 답이 오는지 본다.

    set AGENTFLOW_API_KEY=발급받은키        (Windows)   /   export AGENTFLOW_API_KEY=...   (macOS·Linux)
    python scripts/run_endpoint.py --url https://<slug>-<hash>.<domain>/agent/v1/run --repeat 10

- 발화는 scenarios/scenarios_real.json의 utterance를 쓴다(T7은 오타 발화 → 같은 세션에서 "1번 주소로 진단해 줘").
- 키는 환경 변수로만 받는다. 파일·로그에 남기지 않는다.
- 빌더 호출 한도(키 하나당 1분 70건)를 넘지 않게 요청 사이를 --gap초(기본 1.2초) 띄운다.
- 결과 원문은 work/endpoint_runs/에 JSON으로 남긴다(키는 넣지 않음).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLLOW_UP = {"T7": "1번 주소로 진단해 줘"}


def answer_text(payload: dict) -> str:
    """응답 JSON에서 답변 본문(outputs[0].outputs[0].results.message.text)을 꺼낸다."""
    try:
        return payload["outputs"][0]["outputs"][0]["results"]["message"]["text"]
    except (KeyError, IndexError, TypeError):
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def call(url: str, key: str, text: str, session_id: str | None, timeout: float) -> tuple[str, str | None, float]:
    body = {"input_value": text, "input_type": "chat", "output_type": "chat"}
    if session_id:
        body["session_id"] = session_id
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
                                 headers={"x-api-key": key, "Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            payload = json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}", None, time.time() - t0
    return answer_text(payload), payload.get("session_id"), time.time() - t0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="운영 엔드포인트 반복 실행 점검")
    p.add_argument("--url", required=True, help="호출 주소(…/agent/v1/run)")
    p.add_argument("--file", type=Path, default=ROOT / "scenarios" / "scenarios_real.json")
    p.add_argument("--repeat", type=int, default=10)
    p.add_argument("--only", default="", help="쉼표로 고른 시나리오 ID만(예: T1,T2)")
    p.add_argument("--gap", type=float, default=1.2, help="요청 사이 쉬는 초")
    p.add_argument("--timeout", type=float, default=180.0)
    a = p.parse_args(argv)
    key = os.environ.get("AGENTFLOW_API_KEY", "").strip()
    if not key:
        print("환경 변수 AGENTFLOW_API_KEY에 API 키를 넣어 주세요.")
        return 2
    data = json.loads(a.file.read_text(encoding="utf-8"))
    scenarios = data["scenarios"] if isinstance(data, dict) else data
    only = {s.strip() for s in a.only.split(",") if s.strip()}
    picked = [s for s in scenarios if s.get("utterance") and (not only or s["id"] in only)]

    runs: dict[str, list[dict]] = {s["id"]: [] for s in picked}
    for r in range(1, a.repeat + 1):
        for s in picked:
            text, sid, sec = call(a.url, key, s["utterance"], None, a.timeout)
            turns = [{"in": s["utterance"], "out": text, "sec": round(sec, 1)}]
            if s["id"] in FOLLOW_UP and sid:
                time.sleep(a.gap)
                text2, _, sec2 = call(a.url, key, FOLLOW_UP[s["id"]], sid, a.timeout)
                turns.append({"in": FOLLOW_UP[s["id"]], "out": text2, "sec": round(sec2, 1)})
            digest = hashlib.sha256("\n␞\n".join(t["out"] for t in turns).encode("utf-8")).hexdigest()[:16]
            runs[s["id"]].append({"repeat": r, "hash": digest, "turns": turns})
            print(f"  {r}/{a.repeat} {s['id']}: {digest} ({sum(t['sec'] for t in turns):.1f}초)", flush=True)
            time.sleep(a.gap)

    print("\n| ID | 시나리오 | 반복 일치 | 출력 해시 |\n| --- | --- | --- | --- |")
    same = 0
    for s in picked:
        hashes = [x["hash"] for x in runs[s["id"]]]
        top = max(set(hashes), key=hashes.count)
        same += hashes.count(top) == len(hashes)
        print(f"| {s['id']} | {s.get('title', '')} | {hashes.count(top)}/{len(hashes)} | `{top}` |")
    print(f"\n시나리오 {len(picked)}개 중 {same}개가 {a.repeat}번 모두 같은 답")
    out_dir = ROOT / "work" / "endpoint_runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / time.strftime("run_%Y%m%d_%H%M%S.json")
    out.write_text(json.dumps({"url": a.url, "repeat": a.repeat, "runs": runs}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"원문 저장: {out}")
    return 0 if same == len(picked) else 1


if __name__ == "__main__":
    sys.exit(main())
