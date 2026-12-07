"""표준 MCP 서버 검증: 도구 목록·스키마·어노테이션, stdio·Streamable HTTP 실제 연결."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.request
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from startup_check import core
from startup_check.server import build_server

ROOT = Path(__file__).resolve().parents[1]
TOOLS = [core.TOOL_F1, core.TOOL_F2, core.TOOL_F3, core.TOOL_F4]


def _annotation(tool, name: str):
    ann = tool.annotations
    snake = {"readOnlyHint": "read_only_hint", "openWorldHint": "open_world_hint"}[name]
    return getattr(ann, snake, None) if hasattr(ann, snake) else getattr(ann, name)


async def _flow(client: Client) -> dict:
    listed = await client.list_tools()
    r = await client.call_tool(core.TOOL_F1, {"address": "동대문구 샘플학교길 9", "business": "PC방", "floor": 3, "area": 90})
    sid = json.loads(r.content[0].text)["site_id"]
    r = await client.call_tool(core.TOOL_F4, {"site_id": sid})
    return {"tools": listed.tools, "f4": json.loads(r.content[0].text)}


class InProcessTest(unittest.TestCase):
    def test_tools_schema_and_annotations(self):
        out = asyncio.run(self._run())
        tools = {t.name: t for t in out["tools"]}
        self.assertEqual(list(tools), TOOLS)
        for name in TOOLS:
            with self.subTest(tool=name):
                self.assertTrue(_annotation(tools[name], "readOnlyHint"))
                self.assertFalse(_annotation(tools[name], "openWorldHint"))
        f1_schema = tools[core.TOOL_F1].inputSchema if hasattr(tools[core.TOOL_F1], "inputSchema") else tools[core.TOOL_F1].input_schema
        self.assertEqual(f1_schema["required"], ["address"])
        self.assertEqual(out["f4"]["verdict"], "조건부")

    async def _run(self):
        async with Client(build_server()) as client:
            return await _flow(client)


class StdioTest(unittest.TestCase):
    def test_stdio_subprocess(self):
        async def run():
            params = StdioServerParameters(command=sys.executable, args=["-m", "startup_check"], cwd=str(ROOT))
            async with Client(params) as client:
                return await _flow(client)

        out = asyncio.run(run())
        self.assertEqual([t.name for t in out["tools"]], TOOLS)
        self.assertEqual(out["f4"]["verdict"], "조건부")


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen([sys.executable, "-m", "startup_check", "--http", "--port", str(cls.port)],
                                    cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ})
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                urllib.request.urlopen(cls.base + "/health", timeout=1)
                return
            except OSError:
                time.sleep(0.2)
        cls.proc.kill()
        raise RuntimeError("HTTP 서버가 뜨지 않음")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=10)

    def _post(self, payload: dict, headers: dict | None = None):
        req = urllib.request.Request(
            self.base + "/mcp", data=json.dumps(payload).encode(), method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **(headers or {})},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read().decode()
            return r.status, (json.loads(body) if body else None)

    def test_health(self):
        data = json.loads(urllib.request.urlopen(self.base + "/health").read())
        self.assertEqual((data["status"], data["data_mode"]), ("ok", "SAMPLE"))

    def test_legacy_client_raw_json_rpc(self):
        """2025-03-26 시절 클라이언트처럼 initialize → initialized → tools/list → tools/call."""
        status, init = self._post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "legacy", "version": "0"}}})
        self.assertEqual((status, init["result"]["protocolVersion"]), (200, "2025-03-26"))
        status, _ = self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(status, 202)
        _, listed = self._post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual([t["name"] for t in listed["result"]["tools"]], TOOLS)
        _, called = self._post({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": core.TOOL_F1, "arguments": {"address": "강남구 테헤란로 152", "business": "카페"}}})
        result = called["result"]
        self.assertFalse(result["isError"])
        self.assertNotIn("structuredContent", result)  # 같은 내용을 두 번 보내 토큰을 쓰지 않는다
        self.assertEqual(json.loads(result["content"][0]["text"])["status"], "OUT_OF_SCOPE_REGION")

    def test_sdk_client_over_http_matches_direct(self):
        async def run():
            async with Client(self.base + "/mcp") as client:
                return await _flow(client)

        out = asyncio.run(run())
        direct = core.generate_startup_diagnosis_report(out["f4"]["site_id"])
        self.assertEqual(out["f4"]["report"], direct["report"])


if __name__ == "__main__":
    unittest.main()
