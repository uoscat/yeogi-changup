"""입력 정규화: 주소·층·면적·업종 문자열을 결정론적으로 해석한다.

여기 있는 함수는 모두 순수 함수다(같은 입력이면 같은 출력). DB 조회는 core.py가 한다.
정규식은 중첩 반복을 쓰지 않아 긴 입력에서도 역추적이 폭증하지 않는다.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Iterable, Sequence

from .config import MAX_AREA_M2, PYEONG_TO_M2

SEOUL_GU: tuple[str, ...] = (
    "종로구", "중구", "용산구", "성동구", "광진구", "동대문구", "중랑구", "성북구",
    "강북구", "도봉구", "노원구", "은평구", "서대문구", "마포구", "양천구", "강서구",
    "구로구", "금천구", "영등포구", "동작구", "관악구", "서초구", "강남구", "송파구", "강동구",
)

# 서울 밖 시·도: 주소 맨 앞에 올 때만 본다('세종대로'처럼 길 이름에 든 경우를 피하려고).
_OTHER_REGION_RE = re.compile(
    r"^(부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|충청북|충청남|전북|전남|전라북|전라남|"
    r"경북|경남|경상북|경상남|제주)(?:광역시|특별자치시|특별자치도|도|시)?(?=\s|$)"
)
_SEOUL_PREFIX_RE = re.compile(r"^\s*(?:서울특별시|서울시|서울)(?=\s|$)")

_ROAD_RE = re.compile(r"([가-힣][가-힣0-9]*(?:로|길))\s*(\d{1,5})(?:\s*-\s*(\d{1,5}))?(?!\d)")
_JIBUN_RE = re.compile(r"([가-힣][가-힣0-9]*(?:동|가|리))\s*(산\s*)?(\d{1,5})(?:\s*-\s*(\d{1,5}))?(?!\d)")
# '샘플료 20'처럼 끝 글자(로·길·동)가 틀린 오타: 이름+번호 모양만 잡아 후보 검색에만 쓴다
_LOOSE_RE = re.compile(r"([가-힣][가-힣0-9]{1,30})\s*(\d{1,5})(?:\s*-\s*(\d{1,5}))?(?!\d)")


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def as_text(value: Any) -> str:
    """도구 인자를 문자열로. None은 빈 문자열."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return nfc(str(value)).strip()


def similarity(a: str, b: str) -> float:
    """한글을 자모로 풀어서 비교한 유사도(0~1). '샘플료'↔'샘플로' = 0.875."""
    ja = unicodedata.normalize("NFD", a)
    jb = unicodedata.normalize("NFD", b)
    return SequenceMatcher(None, ja, jb, autojunk=False).ratio()


# ---------------------------------------------------------------- 층

@dataclass(frozen=True)
class Floor:
    gb: str   # 'F' 지상 | 'B' 지하 | 'NA' 미정
    no: int

    @property
    def code(self) -> str:
        return "NA" if self.gb == "NA" else f"{self.gb}{self.no}"

    @property
    def db_gb(self) -> str:
        return "지하" if self.gb == "B" else "지상"

    @property
    def label(self) -> str:
        if self.gb == "NA":
            return "층 미정"
        return f"지하 {self.no}층" if self.gb == "B" else f"{self.no}층"


FLOOR_UNKNOWN = Floor("NA", 0)

_UNKNOWN_WORDS = {"모름", "미정", "몰라", "몰라요", "모르겠음", "모르겠어요", "unknown", "na", "n/a", "?"}
_FLOOR_EXACT: tuple[tuple[re.Pattern[str], str, int | None], ...] = (
    (re.compile(r"^(?:반지하|반지층)$"), "B", 1),
    (re.compile(r"^지하(\d{1,2})층?$"), "B", None),
    (re.compile(r"^b(\d{1,2})f?$"), "B", None),
    (re.compile(r"^-(\d{1,2})층?$"), "B", None),
    (re.compile(r"^지상(\d{1,3})층?$"), "F", None),
    (re.compile(r"^(\d{1,3})층$"), "F", None),
    (re.compile(r"^(\d{1,3})f$"), "F", None),
    (re.compile(r"^(\d{1,3})$"), "F", None),
)
_FLOOR_IN_TEXT: tuple[tuple[re.Pattern[str], str, int | None], ...] = (
    (re.compile(r"반지하"), "B", 1),
    (re.compile(r"지하\s*(\d{1,2})\s*층?"), "B", None),
    (re.compile(r"(?<![0-9A-Za-z가-힣])[Bb]\s*(\d{1,2})\s*[Ff]?(?![0-9A-Za-z])"), "B", None),
    (re.compile(r"지상\s*(\d{1,3})\s*층"), "F", None),
    (re.compile(r"(\d{1,3})\s*층"), "F", None),
    (re.compile(r"(?<![0-9A-Za-z])(\d{1,3})\s*[Ff](?![0-9A-Za-z])"), "F", None),
)


def _make_floor(gb: str, fixed: int | None, match: re.Match[str]) -> Floor | None:
    no = fixed if fixed is not None else int(match.group(1))
    if no < 1:
        return None
    return Floor(gb, no)


def parse_floor(value: Any) -> tuple[Floor | None, bool]:
    """층 인자 해석. 반환: (층, 값이 주어졌는지). 해석 실패면 (None, True)."""
    if isinstance(value, bool):
        return None, False
    if isinstance(value, (int, float)):
        n = int(value)
        if n >= 1:
            return Floor("F", n), True
        if n <= -1:
            return Floor("B", -n), True
        return None, True
    text = as_text(value)
    if not text:
        return None, False
    key = re.sub(r"\s+", "", text.lower())
    if key in _UNKNOWN_WORDS:
        return FLOOR_UNKNOWN, True
    for pattern, gb, fixed in _FLOOR_EXACT:
        m = pattern.match(key)
        if m:
            return _make_floor(gb, fixed, m), True
    found, _ = extract_floor(text)
    return found, True


def extract_floor(text: str) -> tuple[Floor | None, str]:
    """주소 문장 안의 층 표현을 찾아 떼어낸다. 반환: (층 또는 None, 나머지 문장)."""
    for pattern, gb, fixed in _FLOOR_IN_TEXT:
        m = pattern.search(text)
        if m:
            rest = (text[: m.start()] + " " + text[m.end():]).strip()
            return _make_floor(gb, fixed, m), rest
    return None, text


# ---------------------------------------------------------------- 면적

@dataclass(frozen=True)
class Area:
    m2: float | None
    note: str  # '입력 15평 → 49.59㎡' 같은 해석 기록, 미입력이면 ''


_AREA_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(평|㎡|m²|m2|제곱미터|평방미터|sqm)", re.IGNORECASE)
_BARE_NUMBER_RE = re.compile(r"^\d+(?:\.\d+)?$")


def _area_from(number: float, unit: str) -> Area:
    if unit == "평":
        m2 = round(number * PYEONG_TO_M2, 2)
        note = f"{_fmt_num(number)}평 → {_fmt_num(m2)}㎡"
    else:
        m2 = round(number, 2)
        note = ""
    if not (0 < m2 <= MAX_AREA_M2):
        return Area(None, "면적 범위 오류")
    return Area(m2, note)


def _fmt_num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:.2f}".rstrip("0").rstrip(".")


def parse_area(value: Any) -> Area | None:
    """면적 인자 해석. 미입력이면 None, 해석 실패면 Area(None, '해석 실패')."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _area_from(float(value), "㎡")
    text = as_text(value)
    if not text:
        return None
    m = _AREA_RE.search(text)
    if m:
        return _area_from(float(m.group(1)), m.group(2))
    compact = re.sub(r"\s+", "", text)
    if _BARE_NUMBER_RE.match(compact):
        area = _area_from(float(compact), "㎡")
        return Area(area.m2, "단위가 없어 ㎡로 해석") if area.m2 is not None else area
    return Area(None, "해석 실패")


def extract_area(text: str) -> tuple[Area | None, str]:
    """주소 문장 안의 '15평', '50㎡' 같은 면적 표현을 떼어낸다(단위가 있을 때만)."""
    m = _AREA_RE.search(text)
    if not m:
        return None, text
    rest = (text[: m.start()] + " " + text[m.end():]).strip()
    return _area_from(float(m.group(1)), m.group(2)), rest


# ---------------------------------------------------------------- 업종

def business_key(text: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", nfc(text).lower())


def match_business(text: str, aliases: Iterable[tuple[str, str | None]]) -> tuple[str, str | None] | None:
    """가장 긴 별칭 하나를 고른다(길이가 같으면 가나다순). 반환: (별칭, 업종코드 또는 None=범위 밖)."""
    key = business_key(text)
    if not key:
        return None
    ordered = sorted(aliases, key=lambda a: (-len(a[0]), a[0]))
    for alias, code in ordered:
        if alias and alias in key:
            return alias, code
    return None


# ---------------------------------------------------------------- 주소

@dataclass(frozen=True)
class ParsedAddress:
    kind: str                 # 'road' | 'jibun' | 'loose'(끝 글자 오타 의심, 후보 검색 전용) | 'none'
    gu: str | None            # 입력에 적힌 서울 자치구
    other_region: str | None  # 입력 맨 앞의 서울 밖 시·도
    name: str = ""            # 도로명 또는 법정동명
    san: int = 0
    main_no: int = 0
    sub_no: int = 0

    @property
    def key(self) -> str:
        return address_key(self.kind, self.name, self.san, self.main_no, self.sub_no)


def address_key(kind: str, name: str, san: int, main_no: int, sub_no: int) -> str:
    number = f"{main_no}-{sub_no}" if sub_no else f"{main_no}"
    if kind == "jibun" and san:
        number = "산" + number
    return f"{name} {number}"


def find_gu(text: str, names: Sequence[str] = SEOUL_GU) -> str | None:
    best: tuple[int, str] | None = None
    for gu in names:
        i = text.find(gu)
        if i >= 0 and (best is None or i < best[0]):
            best = (i, gu)
    return best[1] if best else None


def parse_address(text: str) -> ParsedAddress:
    s = nfc(text)
    s = re.sub(r"\([^)]*\)", " ", s)          # '(샘플동)' 같은 참고항목 제거
    s = re.sub(r"[,·]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = _SEOUL_PREFIX_RE.sub("", s).strip()

    other = _OTHER_REGION_RE.match(s)
    if other:  # '부산 중구'처럼 서울과 같은 구 이름이 있어도 시·도가 먼저다
        return ParsedAddress("none", None, other.group(1))
    gu = find_gu(s)
    if gu:
        for name in SEOUL_GU:
            s = s.replace(name, " ")
    s = re.sub(r"(\d)\s*번지", r"\1", s)
    s = re.sub(r"(\d)\s*번(?![가-힣])", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()

    road = _ROAD_RE.search(s)
    if road:
        return ParsedAddress("road", gu, None, road.group(1), 0, int(road.group(2)), int(road.group(3) or 0))
    jibun = _JIBUN_RE.search(s)
    if jibun:
        return ParsedAddress(
            "jibun", gu, None, jibun.group(1), 1 if jibun.group(2) else 0,
            int(jibun.group(3)), int(jibun.group(4) or 0),
        )
    loose = _LOOSE_RE.search(s)
    if loose:
        return ParsedAddress("loose", gu, None, loose.group(1), 0, int(loose.group(2)), int(loose.group(3) or 0))
    return ParsedAddress("none", gu, None)
