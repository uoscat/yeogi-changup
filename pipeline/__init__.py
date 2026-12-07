"""실데이터 빌드 파이프라인(00~11). 기획서 2단계 ④와 같은 이름·순서다.

    python -m pipeline.selftest        # 샘플 데이터로 파이프라인 자가 점검(원천 파일 모양 2가지)
    python -m pipeline.run --init      # raw/ 폴더와 입력 양식 만들기
    python -m pipeline.run --inspect   # raw/ 파일 점검표(인코딩·헤더·자동 열 연결)
    python -m pipeline.run --draft     # 00~11 시험 빌드(규칙 원문 대조 전)
    python -m pipeline.run             # 00~11 REAL 빌드

빌드에만 geopandas·shapely·pyproj를 쓰고(requirements-build.txt), 배포하는 MCP 서버는 쓰지 않는다.
자세한 순서는 README '실데이터 DB 빌드'.
"""
