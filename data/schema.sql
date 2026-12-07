-- startup_check_v1.sqlite 스키마
-- 런타임은 읽기 전용(file:...?mode=ro&immutable=1)으로 연다.
-- 좌표는 모두 EPSG:5186(미터), WGS84(lon/lat)는 표시용이다.

-- 1) 메타: 출처·기준일·해시
CREATE TABLE dataset_version (
  dataset_id     TEXT PRIMARY KEY,          -- 'D1_zoning' 등
  name           TEXT NOT NULL,
  provider       TEXT NOT NULL,
  source_url     TEXT NOT NULL,
  license        TEXT NOT NULL,
  source_crs     TEXT,
  reference_date TEXT NOT NULL,             -- 데이터 기준일 YYYY-MM-DD
  downloaded_at  TEXT NOT NULL,
  row_count      INTEGER NOT NULL,
  sha256         TEXT NOT NULL
);
CREATE TABLE build_info (key TEXT PRIMARY KEY, value TEXT NOT NULL);  -- db_version, data_mode, data_fingerprint …

-- 2) 범위
CREATE TABLE sgg_scope (
  sgg_code TEXT PRIMARY KEY CHECK (length(sgg_code) = 5),
  sgg_name TEXT NOT NULL,
  in_scope INTEGER NOT NULL CHECK (in_scope IN (0, 1))  -- 0 = 이웃 구(학교 거리용)
);

-- 3) 필지·주소
CREATE TABLE parcel (
  pnu        TEXT PRIMARY KEY CHECK (length(pnu) = 19),
  sgg_code   TEXT NOT NULL REFERENCES sgg_scope(sgg_code),
  jibun_addr TEXT NOT NULL,
  rep_x REAL NOT NULL, rep_y REAL NOT NULL, -- 대표점(EPSG:5186)
  lon   REAL NOT NULL, lat   REAL NOT NULL, -- 대표점(WGS84)
  area_m2  REAL NOT NULL,
  geom_wkt TEXT NOT NULL                    -- 필지 폴리곤(재계산·감사용)
);
CREATE TABLE address_index (
  addr_key     TEXT NOT NULL,               -- 정규화 키: '샘플로 20', '샘플동 20-3', '샘플동 산12'(구 이름 제외)
  addr_type    TEXT NOT NULL CHECK (addr_type IN ('road', 'jibun')),
  sgg_code     TEXT NOT NULL REFERENCES sgg_scope(sgg_code),
  name         TEXT NOT NULL,               -- 도로명 또는 법정동명(오타 후보 검색용)
  san          INTEGER NOT NULL DEFAULT 0 CHECK (san IN (0, 1)),
  main_no      INTEGER NOT NULL,
  sub_no       INTEGER NOT NULL DEFAULT 0,
  pnu          TEXT NOT NULL REFERENCES parcel(pnu),
  bld_pk       TEXT NOT NULL DEFAULT '',    -- 대장 없는 필지는 ''
  display_addr TEXT NOT NULL,               -- '서울 동대문구 샘플로 20'
  PRIMARY KEY (addr_type, addr_key, pnu, bld_pk)
);
CREATE INDEX ix_addr_lookup ON address_index (addr_type, name, san, main_no, sub_no, sgg_code);
CREATE INDEX ix_addr_pnu ON address_index (pnu, addr_type);

-- 4) 건축물대장
CREATE TABLE building (
  bld_pk          TEXT PRIMARY KEY,
  pnu             TEXT NOT NULL REFERENCES parcel(pnu),
  regstr_kind     TEXT NOT NULL CHECK (regstr_kind IN ('일반', '집합')),
  bld_name TEXT, dong_name TEXT, road_addr TEXT,
  main_purps_name TEXT,
  grnd_flr_cnt INTEGER, ugrnd_flr_cnt INTEGER,
  use_apr_day TEXT
);
CREATE TABLE building_floor (
  bld_pk     TEXT NOT NULL REFERENCES building(bld_pk),
  flr_gb     TEXT NOT NULL CHECK (flr_gb IN ('지상', '지하')),
  flr_no     INTEGER NOT NULL CHECK (flr_no >= 1),
  seq        INTEGER NOT NULL,              -- 같은 층의 여러 용도
  purps_name TEXT NOT NULL,                 -- 대장 표기 그대로
  etc_purps  TEXT,
  use_class  TEXT NOT NULL CHECK (use_class IN ('1종근생', '2종근생', '주택', '기타')),
  area_m2    REAL,
  PRIMARY KEY (bld_pk, flr_gb, flr_no, seq)
);

-- 5) 용도지역·지구단위계획(빌드 때 겹침 계산)
CREATE TABLE parcel_zoning (
  pnu       TEXT NOT NULL REFERENCES parcel(pnu),
  zone_code TEXT NOT NULL,                  -- 원천 코드
  zone_name TEXT NOT NULL,                  -- '제2종일반주거지역'
  share     REAL NOT NULL CHECK (share > 0 AND share <= 1),
  PRIMARY KEY (pnu, zone_code)
);
CREATE TABLE parcel_plan_area (
  pnu       TEXT NOT NULL REFERENCES parcel(pnu),
  plan_name TEXT NOT NULL,
  PRIMARY KEY (pnu, plan_name)
);

-- 6) 학교·출입문·거리
CREATE TABLE school (
  school_id  TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  level      TEXT NOT NULL CHECK (level IN ('유치원','초등학교','중학교','고등학교','특수학교','각종학교','대학')),
  sgg_code   TEXT NOT NULL,
  edu_office TEXT,                          -- 교육지원청(심의 문의처)
  road_addr  TEXT,
  src        TEXT NOT NULL REFERENCES dataset_version(dataset_id)
);
CREATE TABLE school_boundary (
  school_id TEXT PRIMARY KEY REFERENCES school(school_id),
  pnu_list  TEXT NOT NULL,                  -- 부지 필지 PNU JSON 배열
  geom_wkt  TEXT NOT NULL                   -- 필지 합집합(EPSG:5186)
);
CREATE TABLE school_gate (
  gate_id     TEXT PRIMARY KEY,
  school_id   TEXT NOT NULL REFERENCES school(school_id),
  x REAL NOT NULL, y REAL NOT NULL,         -- EPSG:5186
  gate_type   TEXT NOT NULL CHECK (gate_type IN ('정문', '후문', '쪽문')),
  source      TEXT NOT NULL,                -- '현장확인' | '로드뷰' | '샘플'
  verified_at TEXT NOT NULL
);
CREATE TABLE parcel_school_distance (
  pnu          TEXT NOT NULL REFERENCES parcel(pnu),
  school_id    TEXT NOT NULL REFERENCES school(school_id),
  d_boundary_m REAL NOT NULL,               -- 필지 ~ 학교 경계 최단거리(소수 2자리)
  d_gate_m     REAL,                        -- 필지 ~ 출입문 최단거리, 출입문 미확인이면 NULL
  PRIMARY KEY (pnu, school_id)
);
CREATE INDEX ix_psd_pnu ON parcel_school_distance (pnu, d_boundary_m, school_id);

-- 7) 업종·규칙·문구(사람이 작성·검증한 CSV를 적재)
CREATE TABLE business_type (
  biz_code        TEXT PRIMARY KEY,         -- CAFE | RESTAURANT | KARAOKE | PCBANG | CONVENIENCE
  biz_name        TEXT NOT NULL,
  license_name    TEXT NOT NULL,            -- 인허가 업종명
  area_limit_m2   REAL,                     -- 용도 구분 면적 기준
  use_below       TEXT NOT NULL,            -- 기준 미만(또는 기준 없음) 필요 용도
  basis_below     TEXT NOT NULL,            -- '별표1 제3호나목'
  use_above       TEXT,                     -- 기준 이상 필요 용도, NULL = v1 범위 밖
  basis_above     TEXT,
  ledger_change   INTEGER NOT NULL DEFAULT 0 CHECK (ledger_change IN (0, 1)), -- 시행령 제14조④ 단서 대상
  detail_keywords TEXT NOT NULL DEFAULT '[]', -- 대장 세부 용도가 이미 이 업종인지 보는 키워드
  edu_item_no     INTEGER,                  -- 교육환경법 제9조 호(판정에 씀), 없으면 NULL
  edu_note_item   INTEGER,                  -- 판정엔 안 쓰고 체크리스트에만 띄우는 호(편의점 제18호)
  edu_exempt      TEXT NOT NULL DEFAULT '[]', -- 예외 학교급 JSON 배열
  CHECK (use_below IN ('1종근생', '2종근생')),
  CHECK (use_above IS NULL OR use_above IN ('1종근생', '2종근생'))
);
CREATE TABLE biz_alias (
  alias_key TEXT PRIMARY KEY,               -- 공백·기호를 뺀 소문자: '코인노래방', 'pc방'
  biz_code  TEXT REFERENCES business_type(biz_code), -- NULL = 명시적 범위 밖(예: 단란주점)
  note      TEXT
);
CREATE TABLE zoning_rule (
  zone_name   TEXT NOT NULL,
  use_class   TEXT NOT NULL CHECK (use_class IN ('1종근생', '2종근생')),
  biz_code    TEXT NOT NULL DEFAULT '*',    -- 조례가 업종을 따로 정한 경우만 지정
  verdict     TEXT NOT NULL CHECK (verdict IN ('가능','조건부','불가','보류')),
  condition   TEXT,
  legal_basis TEXT NOT NULL CHECK (legal_basis > ''),
  source_url  TEXT NOT NULL,
  verified_at TEXT NOT NULL CHECK (verified_at > ''),
  PRIMARY KEY (zone_name, use_class, biz_code)
);
CREATE TABLE use_compat (
  registered_class TEXT NOT NULL,
  required_class   TEXT NOT NULL,
  verdict TEXT NOT NULL CHECK (verdict IN ('일치','확인필요','대장변경','용도변경','불가')),
  note    TEXT NOT NULL,
  PRIMARY KEY (registered_class, required_class)
);
CREATE TABLE checklist_item (
  biz_code TEXT NOT NULL,                   -- '*' = 공통
  seq      INTEGER NOT NULL,
  text     TEXT NOT NULL,
  PRIMARY KEY (biz_code, seq)
);
CREATE TABLE message_template (key TEXT PRIMARY KEY, text TEXT NOT NULL);
