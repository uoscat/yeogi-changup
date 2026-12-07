"""원천 파일 열 이름 별칭.

키 = 파이프라인 필드, 값 = 파일에서 찾을 열 이름 후보(공백·밑줄·괄호 단위는 무시하고 비교).
같은 데이터라도 받는 곳(건축HUB·서울 열린데이터광장·공공데이터포털·OpenAPI)마다 열 이름이 달라서 후보를 넓게 둔다.
못 찾으면 단계가 멈추면서 파일 헤더를 보여 주고, raw/columns.json으로 직접 연결하게 안내한다.
예) {"D3_building": {"bld_pk": "관리 건축물대장 PK"}}
"""
from __future__ import annotations

# 필지 위치: 코드(시군구·법정동·대지구분·번·지) 또는 이름(시군구명·법정동명·대지위치 문자열) 중 하나만 있어도 된다.
_ADDR_KEYS = {
    "sigungu_cd": ("시군구코드", "sigunguCd", "SIGUNGU_CD"),
    "sigungu_nm": ("시군구명", "시군구코드명", "sigunguCdNm", "자치구명", "자치구"),
    "bjdong_cd": ("법정동코드", "bjdongCd", "BJDONG_CD"),
    "bjdong_nm": ("법정동명", "법정동코드명", "bjdongCdNm", "법정동"),
    "plat_gb_cd": ("대지구분코드", "platGbCd", "PLAT_GB_CD"),
    "plat_gb_nm": ("대지구분코드명", "대지구분", "platGbCdNm", "산여부", "산구분"),
    "bun": ("번", "bun", "BUN", "본번", "주지번", "지번본번"),
    "ji": ("지", "ji", "JI", "부번", "부지번", "지번부번"),
    "plat_plc": ("대지위치", "platPlc", "PLAT_PLC", "대지위치주소", "지번주소", "소재지"),
}
_PK = ("관리건축물대장PK", "mgmBldrgstPk", "MGM_BLDRGST_PK", "건축물대장PK", "건축물대장일련번호", "대장일련번호",
       "건축물대장번호")
_MAIN_ATCH = {
    "main_atch": ("주부속구분코드명", "mainAtchGbCdNm", "MAIN_ATCH_GB_CD_NM", "주부속구분"),
    "main_atch_cd": ("주부속구분코드", "mainAtchGbCd", "MAIN_ATCH_GB_CD"),
}

TITLE = {  # 건축물대장 표제부
    "bld_pk": _PK,
    "regstr_gb": ("대장구분코드명", "regstrGbCdNm", "REGSTR_GB_CD_NM", "대장구분"),
    "regstr_kind": ("대장종류코드명", "regstrKindCdNm", "REGSTR_KIND_CD_NM", "대장종류"),
    "new_plat_plc": ("도로명대지위치", "newPlatPlc", "NEW_PLAT_PLC", "도로명주소", "도로명대지위치주소"),
    # 도로명 주소가 한 열로 없을 때(서울 열린데이터광장): 도로명 + 건물 본번·부번으로 만든다
    "road_name": ("새주소도로코드명", "naRoadCdNm", "도로명"),
    "road_ugrnd": ("새주소지상지하구분코드명", "naUgrndCdNm", "지상지하구분"),
    "road_main": ("새주소주지번", "새주소본번", "naMainBun", "건물본번"),
    "road_sub": ("새주소부지번", "새주소부번", "naSubBun", "건물부번"),
    "bld_name": ("건물명", "bldNm", "BLD_NM", "건축물명"),
    "dong_name": ("동명칭", "동명", "dongNm", "DONG_NM"),
    **_ADDR_KEYS,
    **_MAIN_ATCH,
    "main_purps": ("주용도코드명", "mainPurpsCdNm", "MAIN_PURPS_CD_NM", "주용도"),
    "grnd_flr": ("지상층수", "grndFlrCnt", "GRND_FLR_CNT"),
    "ugrnd_flr": ("지하층수", "ugrndFlrCnt", "UGRND_FLR_CNT"),
    "use_apr_day": ("사용승인일", "useAprDay", "USE_APR_DAY", "사용승인일자"),
}
TITLE_REQUIRED = ("bld_pk", "main_purps")

FLOOR = {  # 건축물대장 층별개요
    "bld_pk": _PK,
    "flr_gb_nm": ("층구분코드명", "flrGbCdNm", "FLR_GB_CD_NM", "층구분", "층구분명", "지상지하구분"),
    "flr_gb_cd": ("층구분코드", "flrGbCd", "FLR_GB_CD"),
    "flr_no": ("층번호", "flrNo", "FLR_NO"),
    "flr_no_nm": ("층번호명", "flrNoNm", "FLR_NO_NM", "층명"),
    "purps": ("주용도코드명", "mainPurpsCdNm", "MAIN_PURPS_CD_NM", "주용도", "층용도"),
    "etc_purps": ("기타용도", "기타용도내용", "etcPurps", "ETC_PURPS"),
    "area": ("면적", "area", "AREA", "바닥면적", "층면적"),
}
FLOOR_REQUIRED = ("bld_pk", "purps")

ZONE_LEDGER = {  # 건축물대장 지역지구구역(검증 지표용)
    **_ADDR_KEYS,
    "gb_nm": ("지역지구구역구분코드명", "용도지역지구구역구분코드명", "jijiguGbCdNm", "JIJIGU_GB_CD_NM", "지역지구구역구분"),
    "zone_nm": ("지역지구구역코드명", "jijiguCdNm", "JIJIGU_CD_NM", "지역지구구역명", "지역지구구역"),
    "etc_zone": ("기타지역지구구역", "기타지역지구구역명", "etcJijigu", "ETC_JIJIGU"),
}
ZONE_LEDGER_REQUIRED = ("zone_nm",)

SCHOOL = {  # 전국초중등학교위치표준데이터(+ 같은 형식으로 적은 대학 목록)
    "school_id": ("학교ID", "학교코드"),
    "name": ("학교명",),
    "level": ("학교급구분", "학교급"),
    "status": ("운영상태",),
    "road_addr": ("소재지도로명주소", "도로명주소"),
    "jibun_addr": ("소재지지번주소", "지번주소"),
    "office": ("교육지원청명",),
    "lat": ("위도", "latitude", "lat"),
    "lon": ("경도", "longitude", "lon", "lng"),
}
SCHOOL_REQUIRED = ("name", "level")

KINDER = {  # 서울시 유치원 일반현황
    "kinder_id": ("유치원코드", "기관코드", "유치원ID", "kindercode"),
    "name": ("유치원명", "기관명", "시설명", "kindername"),
    "addr": ("소재지도로명주소", "도로명주소", "주소", "소재지", "addr"),
    "office": ("교육지원청명", "관할교육지원청", "교육지원청", "officeedu"),
    "status": ("운영상태", "운영여부"),
    "lat": ("위도", "lttdcdnt", "latitude"),
    "lon": ("경도", "lngtcdnt", "longitude"),
}
KINDER_REQUIRED = ("name", "addr")

GATE = {  # raw/D7_gate/gates_manual.csv(07_gates --template로 만든 양식)
    "school_id": ("school_id", "학교ID"),
    "school_name": ("school_name", "학교명"),
    "gate_type": ("gate_type", "출입문구분"),
    "lat": ("lat", "위도"),
    "lon": ("lon", "경도"),
    "x": ("x_5186", "x"),
    "y": ("y_5186", "y"),
    "source": ("source", "확인방법"),
    "verified_at": ("verified_at", "확인일"),
}
GATE_REQUIRED = ("gate_type", "source", "verified_at")

BJDONG_REF = {  # 법정동코드 전체자료(행정표준코드관리시스템) 등
    "code": ("법정동코드", "법정동코드10자리", "bjdongCd", "code"),
    "name": ("법정동명", "법정동명칭", "name"),
    "abolished": ("폐지여부", "폐지구분", "말소여부"),
}
BJDONG_REF_REQUIRED = ("code", "name")
