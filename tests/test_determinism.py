"""재현성: 같은 시나리오를 10번 돌려도 출력 글자가 100% 같아야 한다."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from scripts.scenario_runner import run_all

ROOT = Path(__file__).resolve().parents[1]


class DeterminismTest(unittest.TestCase):
    def test_ten_runs_in_process(self):
        baseline = {r.id: r.outputs for r in run_all("direct")}
        for _ in range(9):
            again = {r.id: r.outputs for r in run_all("direct")}
            self.assertEqual(again, baseline)

    def test_fresh_processes_with_different_hash_seeds(self):
        """PYTHONHASHSEED가 달라도(집합·딕셔너리 순서 의존 없음) 해시가 같아야 한다."""
        expected = {r.id: r.digest for r in run_all("direct")}
        for seed in ("1", "4242"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            out = subprocess.run([sys.executable, "scripts/run_scenarios.py", "--emit-hashes"],
                                 cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", check=True)
            self.assertEqual(json.loads(out.stdout.strip().splitlines()[-1]), expected)

    def test_mcp_path_matches_direct_path(self):
        direct = {r.id: r.outputs for r in run_all("direct")}
        via_mcp = {r.id: r.outputs for r in run_all("mcp")}
        self.assertEqual(via_mcp, direct)


if __name__ == "__main__":
    unittest.main()
