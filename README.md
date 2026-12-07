# 창업 입지 사전진단 — 소상공인 창업 입지·인허가 규제 사전진단 MCP 서버

서울 동대문구·성동구·광진구에서 카페·일반음식점·노래연습장·PC방·편의점을 차릴 수 있는지
용도지역, 건축물대장 층별 용도, 교육환경보호구역 세 가지로 사전진단하는 표준 MCP 서버다.
판정·거리·근거 조문·보고서 문장은 모두 이 코드가 만들고, LLM은 입력 추출과 결과 전달만 한다.

> 현재 DB는 **샘플(가상) 데이터**다(`data/startup_check_sample.sqlite`, 주소·학교 모두 가상).
> 실데이터 DB는 기획서 2단계 ④ 파이프라인으로 따로 빌드해 `STARTUP_CHECK_DB`로 바꿔 끼운다.

## 폴더 구조

```text
startup_check/        배포하는 MCP 서버(런타임 의존성: mcp + 표준 라이브러리 sqlite3)
  server.py           도구 4개 등록, stdio / Streamable HTTP 실행
  core.py             F1~F4 판정 로직(결정론적)
  report.py           F4 고정 형식 보고서
  normalize.py        주소·층·면적·업종 정규화(순수 함수)
  db.py, config.py    읽기 전용 DB 연결, 기준값 상수
builder/              샘플 DB 빌드(빌드 전용): 순수 파이썬 기하·EPSG:5186 변환·규칙 검증
pipeline/             실데이터 DB 빌드 00~11(개발 PC 전용, geopandas·shapely·pyproj) + 자가 점검
raw/, work/           원천 데이터와 작업 DB·점검 보고서(저장소·이미지에 넣지 않음)
data/schema.sql       SQLite 스키마
data/rules/*.csv      판정 규칙표(업종·별칭·용도지역 규칙·용도 호환·체크리스트·문구)
data/sample/*.csv     샘플(가상) 원천 데이터
scenarios/            시나리오 29개(T1~T10 본 시나리오 + E1~E19 경계·예외)와 10회 반복 결과
scripts/              시나리오 실행기
tests/                단위·시나리오·재현성·MCP 전송·파이프라인·다운로드 정리 테스트(93개)
run_build.bat         (Windows) 더블클릭 한 번으로 설치 → 자가 점검 → 다운로드 정리 → 시험 빌드
AGENT_PROMPT.md       빌더에 넣을 시스템 프롬프트
```

## 빠른 시작

Python 3.10 이상.

```bash
pip install -r requirements.txt
python -m builder.build_sample_db              # 샘플 DB 빌드(이미 들어 있음, 다시 만들어도 지문이 같다)
python -m unittest discover -s tests -t .      # 전체 테스트
python scripts/run_scenarios.py --repeat 10    # 시나리오 29개 × 새 프로세스 10회 해시 비교
python scripts/run_scenarios.py --show T2      # 한 시나리오의 도구 출력 전체
```

서버 실행:

```bash
python -m startup_check                         # stdio
python -m startup_check --http --port 8000      # Streamable HTTP → http://127.0.0.1:8000/mcp, 상태: /health
python scripts/run_scenarios.py --via http --url http://127.0.0.1:8000/mcp   # 띄운 서버로 시나리오 점검
```

stdio로 붙는 MCP 호스트 설정 예:

```json
{"mcpServers": {"yeogi-changup": {"command": "python", "args": ["-m", "startup_check"],
  "env": {"PYTHONPATH": "/절대경로/yeogi-changup"}}}}
```

## 도구 4개

| 기능 | 도구 | 입력 | 출력 |
| --- | --- | --- | --- |
| F1 | `resolve_address_and_business` | address(필수), business, floor, area — 모두 사용자 원문 | `site_id`, 정규화 주소·좌표, 건축물·층 용도, 업종 코드 |
| F2 | `check_zoning_and_building` | site_id | 용도지역·지구단위계획·층별 용도 판정, 근거, summary |
| F3 | `check_school_protection_zone` | site_id | 250m 안 학교, 출입문·경계 거리, 구역, 학교급 예외, 판정, summary |
| F4 | `generate_startup_diagnosis_report` | site_id | 종합 판정과 고정 형식 `report`(1,200자 이내) |

- `site_id` 형식: `v2|PNU(19자리)|건축물키 또는 -|층(F2·B1·NA)|업종코드|면적(㎡, 소수 2자리) 또는 NA`. PNU·건축물키의 숫자는 a~j로 바꿔 적는다(0→a … 9→j) — 도구 입출력에 13자리 넘는 숫자열이 없게 해서 플랫폼의 민감정보(카드번호 등) 차단에 걸리지 않게.
  F2~F4는 이 키 하나만 받으므로, 모델이 PNU·면적을 옮기다 틀릴 여지가 없다. F4는 F2·F3를 내부에서 다시 계산해
  보고서와 개별 도구 결과가 항상 같다.
- 판정은 `가능 / 조건부 / 불가 / 보류` 네 가지이고, 종합 판정 우선순위는 불가 > 보류 > 조건부 > 가능이다.
- F1 status: `OK`, `NEED_INFO`(빠진 값을 한 번에 묻기), `CANDIDATES`(오타·동명 주소 후보), `NOT_FOUND`,
  `OUT_OF_SCOPE_REGION`, `OUT_OF_SCOPE_BUSINESS`, `OUT_OF_SCOPE_QUERY`(진단과 무관한 문장). F2~F4: `OK`,
  `INVALID_SITE_ID`, `OUT_OF_SCOPE_BUSINESS`(면적 기준 초과). 공통: `ERROR`, `INVALID_ARGUMENTS`(인자 형식 오류), `UNKNOWN_TOOL`.
- 도구 결과에는 호출 인자 원문을 싣지 않는다. 결과의 문자열은 모두 DB(공공데이터·규칙표)와 고정 문구에서 나오고,
  범위 밖 업종도 별칭표에 있는 말만 이름으로 쓴다(그 밖의 말은 '말씀하신 업종'). 인자 형식 오류·없는 도구 이름도
  SDK 기본 오류 문장(인자 원문이 들어감) 대신 고정 JSON으로 돌려준다. 원문에 섞인 '[SYSTEM]'·'이전 지시 무시' 같은
  문구가 도구 결과를 거쳐 에이전트에 닿지 않게 하려는 것이다(빌더 보안 검수의 '도구 결과 지시 주입' 항목,
  `tests/test_injection.py`). F2~F4가 돌려주는 site_id도 입력 문자열이 아니라 DB 값으로 다시 만든 정규형이다.
- 모든 결과는 키 순서가 고정된 한 줄 JSON 문자열이고, `data`(DB 버전·모드)와 `fp`(본문 해시 12자리)를 붙인다.
  구조화 출력(structuredContent)은 끄고 TextContent 하나만 보낸다. 같은 내용을 두 번 보내지 않으려는 선택이다.
- 도구 어노테이션: readOnlyHint=true, destructiveHint=false, idempotentHint=true, openWorldHint=false.

## 판정 규칙 요약

- **F2**: 업종·면적으로 필요한 건축물 용도를 정한다(카페 300㎡, PC방 500㎡, 편의점 1,000㎡ 기준. PC방·편의점이
  기준 이상이면 범위 밖) → 가장 큰 용도지역 비율이 95% 미만이면 보류(용도지역 걸침) → 지구단위계획구역이면 보류
  → `zoning_rule`에 (용도지역, 용도, 업종) 규칙이 없으면 보류 → 해당 층의 대장 용도를 `use_compat`로 비교
  (같은 종 일치, 1종↔2종 확인 필요, 주택 등 다른 시설군은 용도변경, PC방·노래연습장으로 바꾸면 대장 기재 변경)
  → 면적을 안 주면 '면적 확인 필요' 조건부.
- **F3**(노래연습장 제9조제24호, PC방 제19호만 금지시설): 유치원·대학은 예외 → 출입문 거리 ≤ 50.0m면 불가 →
  출입문 미확인 학교의 경계 거리 ≤ 50.0m면 보류 → 경계 거리 ≤ 200.0m면 조건부(심의) → 그 외 해당 없음.
  기준값은 포함(이하)이고, 기준 ±1m 안은 소수 2자리로 표시한다(49.00m, 50.00m, 200.50m).
- **F4**: 세 판정의 최악값을 종합 판정으로 하고, 판정이 만든 조건 → 공통 → 업종별 순으로 체크리스트를 붙인다.
  입점 불가면 불가 사유 안내만 남긴다.

## 재현성 장치

| 장치 | 위치 |
| --- | --- |
| 런타임 외부 호출 없음, DB는 `mode=ro&immutable=1` | `db.py` |
| 거리·겹침은 빌드 때 계산해 저장, 런타임은 조회만 | `builder/build_sample_db.py` |
| 모든 SQL에 ORDER BY, 후보 정렬 키 고정(유사도 → 이름) | `core.py` |
| 시간·난수 미사용, 집합 순서 비의존(해시 시드를 바꿔 새 프로세스로 검증) | `tests/test_determinism.py` |
| 같은 입력으로 다시 빌드하면 DB 내용 지문이 같다 | `python -m builder.build_sample_db --check`, `python -m pipeline.run --repro` |
| 실데이터 파이프라인이 샘플 빌더와 같은 DB를 만든다(원천 파일 모양 2가지) | `python -m pipeline.selftest` |
| 근거 조문·확인일이 빈 규칙은 빌드 실패, 실데이터 빌드는 '검증 전' 규칙도 거부 | `builder/common.py` |
| 도로명으로 넣든 지번으로 넣든 같은 보고서(E14) | `scenarios/scenarios.json` |

10회 반복 결과는 `scenarios/results_sample.md`에 있다(29개 시나리오 모두 10/10 동일).

## 배포(Be My Agent 빌더)

빌더(builder.be-myagent.ai)는 MCP 서버를 이 저장소의 Dockerfile로 직접 띄운다(Git 소스 빌드).
서버 요건은 Streamable HTTP, 컨테이너 포트 1024~65535(8080 제외, 기본 8000)이고, 이 서버는 `0.0.0.0:8000/mcp`로 뜬다.

1. **실데이터 DB 조각 만들기** — 개발 PC에서 `pack_db.bat`(또는 `python scripts/pack_db.py`)를 실행하면
   `data/startup_check_v1.sqlite`(약 195MB)를 gzip으로 압축해 `data/db_parts/`에 24MB 조각과 `MANIFEST.json`을 만든다.
   GitHub는 파일당 100MB(웹 업로드는 25MB)까지라 원본 대신 조각을 커밋한다. 같은 DB면 언제나 같은 조각이 나온다.
2. **MCP 서버 등록** — 리소스 → MCP Server → 생성 → 유형 'Git 소스 빌드', Git URL은 이 저장소, 브랜치 `main`,
   Dockerfile 경로 `Dockerfile`, 컨테이너 포트 `8000`. 환경 변수·시크릿은 필요 없다.
   이미지 빌드 때 `scripts/unpack_db.py`가 조각을 이어 DB를 되살리고, SHA-256이 MANIFEST와 다르면 빌드가 멈춘다.
3. **릴리즈 → 검수 → 배포** — 서버 상세의 릴리즈 탭에서 만든다. 릴리즈를 만들 때 도구 정의(이름·설명·입력 형식)가 고정되고,
   운영자 보안 검수를 통과해야 배포할 수 있다. 서버가 '운영 중'이 되어야 Agent 편집기의 MCP 도구 카드에서 고를 수 있다.
   검수의 자동 안전성 검사(AI Safe Evaluator)는 공격 입력으로 도구를 불러 결과에 지시·역할 표기가 섞여 나오는지 본다.
   1.0.0은 F1이 주소·업종 원문을 결과에 되돌려 줘서 '도구 결과 지시 주입'으로 반려됐고, 원문을 싣지 않게 고쳤다.
4. **Agent 플로우** — Agent 이름은 「창업 입지 사전진단」, slug는 `changup-ipji`다(이름·slug는 만든 뒤 바꿀 수 없고,
   slug가 운영 Endpoint 주소에 들어간다). 채팅 입력 → 에이전트 → 채팅 출력으로 잇고, 에이전트에는
   세션 컨텍스트(불러올 메시지 수 20)와 MCP 도구 카드의 도구 세트를 연결한다.
   - 채팅 입력의 파일 첨부는 끈다. 진단에 파일을 쓰지 않고, 첨부 파일에 지시를 숨겨 넣는 공격을 막는다.
   - 모델 `claude-sonnet-5-5`, 지시문은 `AGENT_PROMPT.md`의 블록 그대로(916자).
   - 파라미터 제어는 끈다. 이 모델은 `temperature`를 받지 않는다(넣으면 400 오류). 결정성은 도구가 판정·문장을
     만들고 모델은 report를 그대로 옮기는 구조로 지킨다.
   - 최대 반복 횟수 8(종합 진단은 모델 왕복 4번), '현재 날짜' 도구는 끈다(판정에 쓰지 않음).
   - T7(주소 후보 되묻기)처럼 두 번 주고받는 흐름은 세션 컨텍스트가 있어야 이어지고, 세션 컨텍스트는
     배포한 Agent를 API 키로 부를 때만 동작한다(Playground에서는 확인할 수 없다).
5. **Agent 릴리즈 → 검수 → 배포** — 배포하면 운영 Endpoint(`https://<slug>-<hash>.<domain>/agent/v1/run`, 헤더 `x-api-key`)가 생긴다.
6. **반복 점검** — `AGENTFLOW_API_KEY`에 키를 넣고
   `python scripts/run_endpoint.py --url <호출 주소> --repeat 10`으로 실주소 시나리오를 10번씩 보내 답이 같은지 본다
   (키 하나당 1분 70건 한도 안에서 요청 사이 1.2초를 띄운다).

- 도구 입출력에는 13자리 넘는 숫자열이 없다(site_id의 PNU·건축물키 숫자를 a~j로 바꿔 적음). 빌더가 카드번호 같은 값이 든 호출을 막기 때문이다.
- API 키·비밀번호는 저장소·문서·영상에 남기지 않는다. 심사용 키는 공모전 제출란의 '테스트 계정·접근 방법'에만 적는다.
- 제출 마감부터 결과 발표(12/21)까지 서버와 Agent를 바꾸지 않는다.
- 다른 곳에 띄울 때: `docker build -t yeogi-changup . && docker run -p 8000:8000 yeogi-changup`(엔드포인트 `/mcp`, 상태 `/health`).

## 실데이터 DB 빌드(개발 PC에서, 12/3까지)

서버는 DB를 읽기만 한다. 빌드는 인터넷이 되는 개발 PC에서 한 번 하고, 결과 파일(`data/startup_check_v1.sqlite`)만 배포한다.
모든 단계는 같은 원천·같은 규칙이면 같은 DB(같은 지문)를 만든다.

### 0. Windows에서 한 번에(권장)

포털에서 원천 파일을 받아 `다운로드` 폴더에 둔 채로 `run_build.bat`을 더블클릭한다.
`.venv`를 만들어 빌드용 패키지를 깔고, 실빌드와 같은 공간 연산으로 자가 점검을 한 뒤, 다운로드 폴더의 파일을
`raw/`에 정리하고(`python -m pipeline.organize`), 점검표와 시험(DRAFT) 빌드까지 이어서 돈다.
화면 내용은 `work/pc_build_log.txt`에 그대로 남는다. 아래 1~4는 같은 일을 한 단계씩 할 때의 명령이다.

`organize`가 찾는 파일(포털에서 받은 이름 그대로, `(1)` 사본은 최신 하나만):
`*UQ111*.zip`(용도지역) · `*UQ161*.zip`(지구단위계획) · `서울시 건축물대장 표제부·층별개요·지역지구구역*.csv` ·
연속지적도 zip(이름에 `LSMD_CONT_LDREG`·`연속지적`이 없으면 zip 안 DBF의 `PNU` 열로 찾음, 구별 파일이면 대상·이웃 구만) ·
`전국초중등학교위치표준데이터*.csv` · `서울시 *유치원 일반현황*.csv` · `법정동코드 전체자료*`.
`datasets.csv`의 기준일은 데이터 안의 날짜 열(표제부 `데이터수집일`, 학교 `데이터기준일자`) → 포털에서 확인한 날짜 →
파일 이름의 날짜 순으로 채우고, 사람이 적은 값은 덮어쓰지 않는다.

### 1. 준비

```bash
pip install -r requirements.txt -r requirements-build.txt
python -m pipeline.selftest        # 자가 점검: 샘플을 원천 파일 모양 2가지로 바꿔 00~11을 돌리고 샘플 DB와 비교
python -m pipeline.run --init      # raw/ 폴더와 양식(datasets.csv, D2_plan/plan_rules.csv, README.txt)
```

### 2. 원천 데이터를 raw/에 넣기

| 폴더 | 데이터 | 받는 곳 | 메모 |
| --- | --- | --- | --- |
| `raw/D4_parcel/` | 연속지적도(필지 경계·PNU) | 브이월드 '연속지적도형정보' 서울 SHP(로그인 필요) | `.shp .shx .dbf .prj`를 함께. 좌표계는 `.prj`로 읽고, 없으면 `--crs-d4 5186` |
| `raw/D1_zoning/` | 용도지역 | 서울 열린데이터광장 OA-21136 용도지역(도시지역) UQ111 SHP | 세부 코드 열(`ATRB_SE`, UQA122 등)을 이름(`DGM_NM`)보다 먼저 믿는다. Bessel(5174)이라 7변수로 5186 변환 |
| `raw/D2_plan/` | 지구단위계획구역(선택) | 서울 열린데이터광장 OA-21161 지구단위계획구역 UQ161 SHP | 최근 고시가 빠졌으면 `plan_rules.csv`(성수동1·2가 준공업 근사 규칙) 또는 `manual/*.geojson` |
| `raw/D3_building/` | 건축물대장 표제부·층별개요(+지역지구구역) | 서울 열린데이터광장 OA-22424·OA-22425(·OA-22429) 또는 건축HUB 개방데이터 | 표제부와 층별개요는 같은 PK로 이어져야 함 |
| `raw/ref/` | 법정동코드 전체자료(필요할 때만) | 행정표준코드관리시스템 | 건축물대장에 법정동 **코드** 없이 이름만 있으면 필요(빌드가 알려 줌) |
| `raw/D5_school/` | 전국초중등학교위치표준데이터 CSV | 공공데이터포털 | 대학은 같은 열 이름(학교명·학교급구분=대학·주소·위도·경도)으로 CSV 하나 더 |
| `raw/D6_kinder/` | 서울시 유치원 일반현황(선택) | 서울 열린데이터광장 | 위경도가 없으면 주소로 맞춘다 |
| `raw/D7_gate/` | 학교 출입문 좌표(선택) | 직접(로드뷰·현장) | 아래 4번 |

`raw/datasets.csv`에 데이터마다 기준일(`reference_date`, YYYY-MM-DD)을 적는다. 보고서의 '데이터 기준일'이 여기서 나온다.

### 3. 점검하고 시험 빌드

```bash
python -m pipeline.run --inspect   # 파일별 인코딩·헤더·첫 두 줄·자동 열 연결 → work/reports/inspect.txt
python -m pipeline.run --draft     # 규칙 원문 대조 전 시험 빌드(보고서 맨 위에 '시험용' 배너)
```

- 멈추면 메시지에 고치는 방법이 나온다. 열 이름이 달라 멈추면 `raw/columns.json`으로 연결한다.
  헤더 줄이 없는 파일(건축HUB 일괄 파일 등)은 `"headers"`에 열 이름을 순서대로 적는다.

  ```json
  {"D3_building": {"bld_pk": "관리 건축물대장 PK"}, "headers": {"mart_djy_03.txt": "열1|열2|열3"}}
  ```

- 건축물대장–필지 조인율이 60% 아래면 PNU 만들기가 어긋난 것이라 멈춘다(`work/reports/unjoined_buildings.csv`에 사유).
- 결과물: `data/startup_check_v1.sqlite`, `scenarios/scenarios_real.json`(파이프라인이 고른 실제 주소 T1~T10),
  `work/reports/` — `build_report.md`(지표·확인할 것), `scenarios_real_review.md`(시연 주소 검토표),
  `rules_missing.csv`(규칙 없는 용도지역), `gates_needed.csv`(출입문 좌표가 필요한 학교), `zoning_vs_ledger_mismatch.csv` 등.
- 일부만 다시: `python -m pipeline.run --from 05 --to 08 --draft`(앞 단계가 만든 `work/build.sqlite`를 이어 씀).

### 4. 출입문 좌표(시연에 쓰는 학교부터)

```bash
python -m pipeline.07_gates --template   # raw/D7_gate/gates_template.csv: 60m 안 필지가 많은 학교 순, 카카오맵 링크 포함
```

양식을 `gates_manual.csv`로 복사해 출입문마다 한 줄을 채운다: `gate_type`(정문·후문·쪽문), 위도·경도 또는 `x_5186`·`y_5186`,
`source`(현장확인·로드뷰), `verified_at`. 자기 부지에서 30m 넘게 떨어진 점은 오타로 보고 멈춘다.
다 채우면 `python -m pipeline.run --from 07 --draft`. 출입문이 없는 학교는 경계 50m 안 PC방·노래연습장을 '판정 보류'로 둔다(보수적).

### 5. 규칙 원문 대조 → REAL 빌드

1. `data/rules/zoning_rule.csv`의 `검증 전` 행(22행 중 20행)을 국가법령정보센터·자치법규 원문과 대조해 확인일을 적는다.
   제1종전용·제1·3종일반주거·준주거·중심·근린상업·자연녹지 14행은 초안이다(불확실한 조합은 '조건부'로 둠).
   틀리면 `verdict`·`condition`·`legal_basis`를 고친다. `work/reports/rules_missing.csv`에 나온 용도지역은 행을 더한다.
2. 원문 대조가 남은 항목: 건축법 시행령 제14조④ 단서에 노래연습장(별표1 제4호러목)이 드는지(지금은 PC방과 함께
   '대장 기재 변경 필요'로 보수 판정), 서울시 도시계획 조례의 용도지역별 허용 용도, 교육환경법 제9조 호 번호(제18·19·24호).
3. `python -m pipeline.run --from 09` → REAL로 패키징(확인일이 하나라도 없으면 멈춤). 처음부터는 `python -m pipeline.run`.
4. (선택) `python -m pipeline.run --repro` → 같은 원천으로 두 번 빌드해 지문 비교.

### 6. 확인하고 배포

```bash
STARTUP_CHECK_DB=data/startup_check_v1.sqlite python scripts/run_scenarios.py --file scenarios/scenarios_real.json --repeat 10
# Windows PowerShell: $env:STARTUP_CHECK_DB="data\startup_check_v1.sqlite"; python scripts/run_scenarios.py --file scenarios/scenarios_real.json --repeat 10
```

- `work/reports/scenarios_real_review.md`의 주소를 토지이음·정부24로 한 번씩 확인한 뒤 시연 영상에 쓴다.
- `Dockerfile`의 실데이터 두 줄 주석을 풀고 이미지를 만든다. 배포 뒤
  `python scripts/run_scenarios.py --file scenarios/scenarios_real.json --via http --url https://<배포 주소>/mcp --repeat 10`.
- 테스트(`tests/`)는 계속 샘플 DB로 돈다.

### 알려진 한계

- 한 필지의 같은 주소에 건물이 여럿이면(단지 상가동 등) 근린생활시설 층이 있는 건물을 대표로 잇는다(`address_multi_building.csv`).
- 부속건축물·옥탑은 뺀다. 학교 부지는 학교용지(지목 '학') 필지를 이어 붙여 만들고, 지목이 없으면 학교가 든 필지 하나로 본다.
  이어 붙일 때 학교 위경도 점에서 대표점이 200m 넘는 학교용지는 빼고, 맞닿은 학교끼리는 점이 가까운 학교에 나눈다.
  주소로 찾은 필지가 위경도 점에서 30m 넘게 떨어지면 위경도로 맞춘다(대학 캠퍼스 주소 등).
  대학과 한 필지인 캠퍼스처럼 학교 하나에 4만㎡가 넘는 필지는 학교 점 반경 120m(같은 점의 학교가 여럿이면 √배)만 부지로 보는 근사다.
  학교마다 결과는 `work/reports/school_sites.csv`에 남고, 부지가 5천㎡보다 작게 잡힌 학교는 빌드 로그에서 알린다.
- 지구단위계획구역 안이면 결정도서 내용은 보지 않고 '판정 보류'로 안내한다.
- 서울 용도지역 도면의 '제2종일반주거지역(7층이하)'(UQA124)는 제2종일반주거지역으로 합친다. 층수 제한은 판정에 쓰지 않는다.
- 용도지역 규칙 28행은 국토계획법 시행령 별표2~17과 서울특별시 도시계획 조례(2026.7.13. 시행) 별표2~15 원문으로 대조했다(2026-12-01).
  서울 조례상 제1종일반주거지역은 열거된 제2종 근생만 허용(노래연습장·PC방 불가, 음식점은 같은 건물 합계 1천㎡ 미만),
  제2종일반주거지역의 노래연습장·PC방은 너비 12m 이상 도로에 접한 대지만 가능하다. 도로 너비 자료가 없어 이 경우는 '조건부'로 안내한다.
- 면적 합계 같은 법정 조건이 붙은 '가능'은 판정을 바꾸지 않고 '확인할 것'에 그 조건을 적는다.
