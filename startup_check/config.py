"""고정 상수. 판정 기준값은 모두 여기 한 곳에만 둔다."""
from __future__ import annotations

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent
DEFAULT_DB = PROJECT_DIR / "data" / "startup_check_sample.sqlite"

SERVER_NAME = "yeogi-changup"
SITE_ID_VERSION = "v2"  # v2: 필지·건물 번호의 숫자를 a~j로 바꿔 긴 숫자열이 없게(빌더의 카드번호 같은 값 차단 대비)


def db_path() -> Path:
    """환경변수 STARTUP_CHECK_DB가 있으면 그 파일, 없으면 샘플 DB."""
    env = os.environ.get("STARTUP_CHECK_DB", "").strip()
    return Path(env).expanduser().resolve() if env else DEFAULT_DB


# 교육환경법 제8조: '50미터까지', '200미터까지' → 같은 값은 포함(이하)
ABSOLUTE_ZONE_M = 50.0
RELATIVE_ZONE_M = 200.0
SEARCH_RADIUS_M = 250.0
NEAR_THRESHOLD_M = 1.0       # 기준값 ±1m 안은 소수 2자리로 표시

ZONING_MAJOR_SHARE = 0.95    # 가장 큰 용도지역 비율이 이 값 미만이면 '용도지역 걸침'
PYEONG_TO_M2 = 400 / 121     # 1평 = 400/121㎡
MAX_AREA_M2 = 100_000.0

ADDRESS_FUZZY_CUTOFF = 0.75  # 자모 단위 유사도
ADDRESS_NUMBER_WINDOW = 10   # 건물번호·지번 오타 후보 범위(±)
MAX_CANDIDATES = 3

# 종합 판정 우선순위: 입점 불가 > 판정 보류 > 조건부 > 입점 가능
VERDICT_RANK = {"가능": 0, "조건부": 1, "보류": 2, "불가": 3}
VERDICT_LABEL = {"가능": "입점 가능", "조건부": "조건부", "불가": "입점 불가", "보류": "판정 보류"}

MAX_REPORT_CHARS = 1200
MAX_CHECKLIST = 6
MAX_SCHOOLS_LISTED = 3

CLASS_LABEL = {
    "1종근생": "제1종 근린생활시설",
    "2종근생": "제2종 근린생활시설",
    "주택": "주택",
    "기타": "기타 용도",
}
