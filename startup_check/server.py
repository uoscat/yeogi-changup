"""표준 MCP 서버(Python `mcp` SDK). 전송 방식은 stdio(기본)와 Streamable HTTP 두 가지.

    python -m startup_check                       # stdio
    python -m startup_check --http --port 8000    # Streamable HTTP → http://127.0.0.1:8000/mcp

HTTP는 stateless + JSON 응답으로 띄운다. 세션 상태가 없어 서버를 여러 대로 늘려도 결과가 같다.
도구는 모두 읽기 전용이며, 결과는 키 순서가 고정된 JSON 문자열(TextContent 하나)이다.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Annotated, Any, Callable

from pydantic import Field, ValidationError

from . import __version__, config, core, db

try:  # mcp 2.x: FastMCP → MCPServer 로 이름이 바뀌었다
    from mcp.server.mcpserver import MCPServer as _Server

    MCP_V2 = True
except ImportError:  # pragma: no cover - mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore[no-redef]

    MCP_V2 = False
from mcp.types import ToolAnnotations

log = logging.getLogger("startup_check")

INSTRUCTIONS = (
    "서울 동대문구·성동구·광진구의 카페·일반음식점·노래연습장·PC방·편의점 창업 입지·인허가 사전진단 도구입니다. "
    "순서: resolve_address_and_business → check_zoning_and_building·check_school_protection_zone → "
    "generate_startup_diagnosis_report. 판정·거리·근거 조문은 모두 도구가 만들며, "
    "generate_startup_diagnosis_report의 report는 수정 없이 그대로 전달하세요."
)

TOOL_PARAMS = {
    core.TOOL_F1: ("address", "business", "floor", "area"),
    core.TOOL_F2: ("site_id",),
    core.TOOL_F3: ("site_id",),
    core.TOOL_F4: ("site_id",),
}

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

SiteId = Annotated[str, Field(description="resolve_address_and_business가 돌려준 site_id를 그대로 넣는다. 예: v2|bbcdajjjaabaacaaaaa|bbcda-Saaab|F2|KARAOKE|50.00")]


def _run(tool: str, fn: Callable[..., dict[str, Any]], *args: Any) -> str:
    try:
        return core.to_json(fn(*args))
    except db.DatabaseMissing:
        log.error("DB missing: %s", config.db_path())
        return core.to_json({"tool": tool, "status": "ERROR",
                             "message": "진단 DB를 찾을 수 없어요. 서버 설정(STARTUP_CHECK_DB)을 확인해 주세요."})
    except Exception:  # noqa: BLE001 - 내부 오류를 그대로 노출하지 않는다
        log.exception("tool %s failed", tool)
        return core.to_json({"tool": tool, "status": "ERROR", "message": "도구 실행 중 오류가 났어요. 잠시 후 다시 시도해 주세요."})


def _rejected(name: str, exc: Exception) -> dict[str, Any]:
    """인자 검증 실패·없는 도구 이름을 고정 문구로 바꾼다. 호출 인자 값은 한 글자도 싣지 않는다."""
    if name not in TOOL_PARAMS:
        return {"tool": "-", "status": "UNKNOWN_TOOL", "message": "없는 도구예요.", "tools": list(TOOL_PARAMS)}
    fields: list[str] = []
    cause = exc.__cause__
    if isinstance(cause, ValidationError):
        known = set(TOOL_PARAMS[name])
        fields = sorted({str(e["loc"][0]) for e in cause.errors() if e.get("loc") and str(e["loc"][0]) in known})
    return {"tool": name, "status": "INVALID_ARGUMENTS", "message": "도구 인자 형식이 올바르지 않아요.", "fields": fields}


def _safe_server_class(base: type) -> type:
    """SDK는 인자 검증 오류를 pydantic 문장 그대로(input_value=호출 인자 원문) 결과에 싣는다.
    그 원문에 '[SYSTEM]·이전 지시 무시' 같은 문구가 들어 있으면 도구 결과를 거쳐 에이전트에 닿으므로,
    도구 호출 오류는 모두 고정 문구 JSON으로 바꿔 돌려준다."""
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
    from mcp.shared.exceptions import MCPError
    from mcp.types import CallToolResult, TextContent

    class SafeServer(base):  # type: ignore[misc, valid-type]
        async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
            try:
                return await super().call_tool(name, arguments, context)
            except MCPError:
                raise
            except ToolError as exc:
                if isinstance(exc, UnexpectedToolError):
                    log.error("tool %r crashed", name if name in TOOL_PARAMS else "-", exc_info=exc)
                else:
                    log.info("tool %r rejected", name if name in TOOL_PARAMS else "-")
                body = _rejected(name, exc)
                return CallToolResult(content=[TextContent(type="text", text=core.to_json(body))], is_error=True)

    SafeServer.__name__ = SafeServer.__qualname__ = f"Safe{base.__name__}"
    return SafeServer


def build_server() -> Any:
    kwargs: dict[str, Any] = {"name": config.SERVER_NAME, "instructions": INSTRUCTIONS}
    if MCP_V2:
        kwargs["version"] = __version__
    server_cls = _safe_server_class(_Server) if MCP_V2 else _Server
    mcp = server_cls(**kwargs)

    @mcp.tool(
        name=core.TOOL_F1,
        title="F1 주소·업종 확인",
        description=(
            "[1단계] 사용자 문장의 주소·업종·층·면적을 정규화해 site_id를 만든다. "
            "대상: 서울 동대문구·성동구·광진구 / 카페·일반음식점·노래연습장·PC방·편의점. "
            "status가 OK면 site_id를 다음 도구에 그대로 넘긴다. NEED_INFO·CANDIDATES·OUT_OF_SCOPE_*·NOT_FOUND면 "
            "message(와 candidates)를 사용자에게 그대로 전달하고 답을 받아 다시 부른다."
        ),
        annotations=READ_ONLY,
        structured_output=False,
    )
    def resolve_address_and_business(
        address: Annotated[str, Field(description="사용자가 말한 주소 원문(도로명 또는 지번). 예: '동대문구 샘플로 20'")],
        business: Annotated[str, Field(description="사용자가 말한 업종 원문. 예: '코인노래방', '카페'. 말하지 않았으면 빈 문자열")] = "",
        floor: Annotated[str | int | None, Field(description="입점 층 원문. 예: '2층', '지하1층', 'B1'. 모르면 '모름', 말하지 않았으면 비움")] = None,
        area: Annotated[str | float | None, Field(description="영업장 면적 원문. 예: '50㎡', '15평'. 말하지 않았으면 비움")] = None,
    ) -> str:
        return _run(core.TOOL_F1, core.resolve_address_and_business, address, business, floor, area)

    @mcp.tool(
        name=core.TOOL_F2,
        title="F2 용도지역·건축물 용도 판정",
        description=(
            "[2단계] site_id로 용도지역·지구단위계획구역과 건축물대장 층별 용도를 규칙표로 판정한다"
            "(입점 가능/조건부/입점 불가/판정 보류). 설명은 결과의 summary와 basis만 근거로 한다."
        ),
        annotations=READ_ONLY,
        structured_output=False,
    )
    def check_zoning_and_building(site_id: SiteId) -> str:
        return _run(core.TOOL_F2, core.check_zoning_and_building, site_id)

    @mcp.tool(
        name=core.TOOL_F3,
        title="F3 교육환경보호구역 판정",
        description=(
            "[2단계] site_id로 250m 안 학교의 출입문·경계 거리를 조회해 교육환경보호구역(출입문 50m 절대, 경계 200m 상대)을 판정한다. "
            "노래연습장(제9조제24호)·PC방(제19호)만 금지시설이며 유치원·대학은 예외다. 거리는 미리 계산된 값이다."
        ),
        annotations=READ_ONLY,
        structured_output=False,
    )
    def check_school_protection_zone(site_id: SiteId) -> str:
        return _run(core.TOOL_F3, core.check_school_protection_zone, site_id)

    @mcp.tool(
        name=core.TOOL_F4,
        title="F4 종합 진단 보고서",
        description=(
            "[3단계] site_id로 F2·F3를 다시 계산해 종합 판정·근거표·체크리스트·데이터 기준일이 든 고정 형식 보고서를 만든다. "
            "반환된 report를 한 글자도 바꾸지 말고, 앞뒤에 말을 붙이지 말고 그대로 사용자에게 출력한다."
        ),
        annotations=READ_ONLY,
        structured_output=False,
    )
    def generate_startup_diagnosis_report(site_id: SiteId) -> str:
        return _run(core.TOOL_F4, core.generate_startup_diagnosis_report, site_id)

    try:
        from starlette.requests import Request
        from starlette.responses import JSONResponse

        @mcp.custom_route("/health", methods=["GET"])
        async def health(request: Request) -> JSONResponse:  # noqa: ARG001
            try:
                return JSONResponse({"server": config.SERVER_NAME, "version": __version__, **core.health()})
            except db.DatabaseMissing:
                return JSONResponse({"status": "error", "reason": "db missing"}, status_code=503)
    except (ImportError, AttributeError):  # pragma: no cover - custom_route가 없는 구버전
        pass

    return mcp


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m startup_check", description="「여기 창업해도 될까?」 MCP 서버")
    p.add_argument("--http", action="store_true", help="Streamable HTTP로 실행(기본은 stdio)")
    p.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    p.add_argument("--path", default=os.environ.get("MCP_PATH", "/mcp"), help="MCP 엔드포인트 경로")
    p.add_argument("--db", default=None, help="진단 DB 경로(기본: data/startup_check_sample.sqlite)")
    p.add_argument("--allowed-hosts", default=os.environ.get("ALLOWED_HOSTS", ""),
                   help="Host 헤더 허용 목록(쉼표 구분). 터널·프록시 뒤에서 127.0.0.1로 띄울 때 지정")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if args.db:
        os.environ["STARTUP_CHECK_DB"] = args.db
    try:
        info = core.health()
        log.info("DB %s (%s) %s", info["db_version"], info["data_mode"], config.db_path())
    except db.DatabaseMissing as exc:
        log.error("%s — python -m builder.build_sample_db 로 샘플 DB를 먼저 만드세요.", exc)
        raise SystemExit(2) from exc

    mcp = build_server()
    use_http = args.http or os.environ.get("MCP_TRANSPORT", "").lower() in ("http", "streamable-http")
    if not use_http:
        mcp.run("stdio")
        return

    security = None
    hosts = [h.strip() for h in args.allowed_hosts.split(",") if h.strip()]
    if hosts:
        from mcp.server.transport_security import TransportSecuritySettings

        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts + [f"{h}:*" for h in hosts if ":" not in h],
            allowed_origins=[f"https://{h}" for h in hosts] + [f"http://{h}" for h in hosts],
        )
    log.info("Streamable HTTP http://%s:%s%s (stateless, JSON)", args.host, args.port, args.path)
    if MCP_V2:
        mcp.run("streamable-http", host=args.host, port=args.port, streamable_http_path=args.path,
                stateless_http=True, json_response=True, transport_security=security)
    else:  # pragma: no cover - mcp 1.x
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        mcp.settings.streamable_http_path = args.path
        mcp.settings.stateless_http = True
        mcp.settings.json_response = True
        if security is not None:
            mcp.settings.transport_security = security
        mcp.run("streamable-http")
