# 「여기 창업해도 될까?」 MCP 서버 (Streamable HTTP, 포트 8000, 경로 /mcp)
# Be My Agent 빌더의 'Git 소스 빌드'용. 실데이터 DB는 data/db_parts/의 gzip 조각을 이미지 안에서 되살린다.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STARTUP_CHECK_DB=/app/data/startup_check_v1.sqlite

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY startup_check ./startup_check
COPY scripts/unpack_db.py ./scripts/unpack_db.py
COPY data/db_parts ./data/db_parts
# 조각·압축본·DB의 SHA-256이 MANIFEST.json과 다르면 여기서 빌드가 멈춘다
RUN python scripts/unpack_db.py data/db_parts data/startup_check_v1.sqlite && rm -rf data/db_parts

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["python", "-m", "startup_check", "--http", "--host", "0.0.0.0", "--port", "8000"]
