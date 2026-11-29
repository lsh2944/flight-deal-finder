---
name: flight-search
description: 실행할 때마다 출발지·도착지·날짜를 사용자에게 물은 뒤, 그 조건의 항공권 최저가와 항공사 특가를 무료 웹검색·약관 허용 항공사 브라우저 검색으로 새로 조사해 search_log/ 에 기록하고 리포트를 만든다. 사용자가 /flight-search 로 실행할 때 사용.
---

# flight-search

매 실행은 **새로 검색**한다. 과거 실행의 운임은 재사용하지 않는다(새 편·가격 변동 반영). 과거 결과는 `search_log/`에 보관만 한다.

- 인자 없음(`/flight-search`): 운임 검색. 0단계 질문 5개(마지막이 "특가 현황도 같이?")로 시작한다.
- 인자 `특가`(`/flight-search 특가`, "특가만" 등 같은 뜻 포함): 출발지·날짜를 묻지 않고 **특가 확인 절차**(아래)만 한다.

## 반드시 지킬 원칙

- 무료 도구만: WebSearch, WebFetch, 그리고 `python -m fdf`(표준 라이브러리 + 무료 환율 API). 유료 API·유료 서비스 사용 금지.
- 약관·저작권: `docs/search-method.md` 3절을 따른다. 자동 수집 금지 사이트의 검색 결과 페이지는 WebFetch로 반복 조회하지 않고 검색 엔진 요약만 참고(`confidence: "snippet"`). 본문·이미지는 저장하지 않는다.
- 지어내지 않는다: 출처 URL로 확인한 값만 기록한다. 확인 못 한 항공사·사이트는 `failures`에 남긴다. 추정 가격·추정 세일 기간을 넣지 않는다.
- 로그인, CAPTCHA, 예약·결제 진행 금지.

## 절차

0. **검색 조건 묻기 (매번 필수, 건너뛰지 않음)**: 질문 도구(AskUserQuestion)로 하나씩 묻는다. 직전 실행 값이 있으면(`search_log/` 최신 폴더의 `params.json`) "지난번과 같게(값 표시)" 선택지를 첫 번째로 두고, 다른 값은 직접 입력(Other)으로 받는다.
   1. 출발지 (도시 또는 공항)
   2. 도착지 (도시 또는 공항)
   3. 출발일 (하루 또는 범위)
   4. 귀국일, 또는 편도
   5. "등록 항공사 전체의 특가 현황도 같이 알려드릴까요?" — 예 / 아니요. 예면 운임 검색 7단계 요약 뒤에 **특가 확인 절차**를 이어서 하고, 그 결과를 함께 요약한다(운임 검색 중 조사한 특가는 중복 조사하지 않고 그대로 반영).
   - 도시 이름은 공항 코드 목록과 도시 코드 노선키로 바꾼다(예: 도쿄 → NRT,HND / 키 TYO, 방콕 → BKK,DMK / 키 BKK, 서울 → ICN,GMP / 키 SEL, 오사카 → KIX,ITM / 키 OSA). 바꾼 결과(공항·노선키·날짜·왕복/편도·체류 박수)를 한 줄로 보여 주고, 애매하거나 처음 보는 도시면 확인받은 뒤 진행한다.
   - 사용자가 답에 다른 조건(경유 수, 시간대, 수하물 등)을 함께 말하면 이번 실행만 `--set key=value`로 반영한다. 말하지 않은 조건은 `config/routes.toml`의 `[defaults]`를 쓴다(기본값을 묻지 않는다).

1. **계획 받기**: 프로젝트 루트에서 실행.
   ```
   python -m fdf prepare --key TYO-BKK --name 도쿄-방콕 --origin NRT,HND --destination BKK,DMK --depart 2027-02-06 --return 2027-02-09 [--depart-end YYYY-MM-DD] [--one-way] [--set max_stops=0]
   ```
   - `search_log/<날짜시각>_<노선키>/`가 만들어지고 `params.json`이 저장된다.
   - 오류(지난 날짜, 형식 오류)면 사용자에게 알리고 조건을 다시 묻는다.
   - 출력의 `conditions`, `sample_depart_dates`, `airlines`, `browser_targets`, `known_sales`(`needs_recheck`), `known_sources`, `log_dir`, `results_file`을 기억한다.
1-1. **운항 항공사 재확인 (매번, 웹검색 1~2회)**: `airlines`는 확정 명단이 아니라 참고 기록이다(사용자 결정). 그 노선의 직항과 허용 경유(`max_stops`·`allowed_via`) 운항 항공사를 웹검색으로 확인해 목록과 비교한다(예: "東京 バンコク 直行便 航空会社", 노선 정보 사이트·공항 취항 안내의 공개 정보).
   - 목록에 없는 운항 항공사: `config/airlines.toml`에 이미 다른 노선으로 있으면 `routes`에 노선키만 추가(약관 판정 재사용). 처음 보는 항공사는 `browser_access = "unknown"`으로 추가하고 약관을 확인할지 사용자에게 묻는다(확인 전에는 브라우저 검색 금지, 웹검색 특가 조사는 가능).
   - 운항하지 않게 된 항공사(출처로 확인된 경우만): 그 노선키를 `routes`에서 빼고 요약에 알린다. 불확실하면 빼지 않는다.
   - `airlines_missing: true`(처음 검색하는 노선)도 같은 방법으로 목록을 만든다. 추가 후 `prepare`를 다시 실행할 필요는 없고 그 항공사들을 이번 조사 대상으로 쓴다.
   - 노선과 맞지 않는 항공사(예: 유럽 노선의 동남아 저가항공)는 목록에 있어도 조사하지 않는다.

2. **특가 재확인**: `known_sales` 중 `needs_recheck: true`인 항목을 출처 URL에서 다시 확인 → `sale_rechecks`에 `confirmed` / `ended` / `not_found`로 기록.

3. **특가 조사** (`airlines`의 저가·대형 항공사 모두):
   - 각 항공사의 일본어·한국어 공식 사이트에서 진행 중·예정 특가를 찾는다. `known_sources`에 URL이 있으면 거기부터 본다.
   - 과거 특가 시기도 조사한다(공식 보도자료·뉴스로 출처가 있는 것만). 과거 건은 지난 날짜 그대로 넣으면 자동으로 `ended` 이력이 된다.
   - 확인한 특가 페이지 URL은 `sources`에 `ok: true`, 열리지 않은 기존 URL은 `ok: false`로 기록.
   - 특가가 이번 노선(또는 경유 구간)에 해당하는지 `covers_route`로 표시.

4. **운임 조사**: `docs/search-method.md` 1~2절 기준.
   - `sample_depart_dates` 각 날짜 ±`flex_days`를 대상으로, 항공사 공식 운임 캘린더 → OTA·비교 사이트의 공개 정보 순으로 확인.
   - 직항(`max_stops`=0 기준)을 먼저, `max_stops`≥1이면 `allowed_via`(한국 공항) 경유 조합도 확인. 같은 항공사 연결편과 직접 환승(`self_transfer: true`) 조합을 구분한다.
   - 왕복은 왕복 운임과 편도 2장 조합을 모두 기록(편도는 `trip: "one-way"`로 가는 편·오는 편 각각).
   - `markets`의 각 시장(일본 사이트 JPY, 한국 사이트 KRW)에서 **같은 편**을 찾을 수 있으면 둘 다 기록한다(편명 필수 → 가격차 비교에 쓰임). 차이가 없으면 리포트가 자동으로 "차이 없음"으로 처리한다.
   - 수하물(`baggage_kg`) 포함 여부와 요금을 확인해 `price_includes.checked_bag`, `baggage_fee`에 넣는다. 모르면 비워 둔다(추정 금지).

4-1. **브라우저 날짜 검색** (`browser_targets`의 항공사만, `docs/search-method.md` 6절):
   - 앱 내장 브라우저(`mcp__Claude_Browser__*`)로 각 항공사 공식 사이트에서 사람이 하듯 날짜를 지정해 검색한다. `browser_targets`에 없는 항공사(약관 금지·애매·미확인)는 브라우저로 열지 않는다.
   - `terms_recheck: true`면 검색 전에 `terms_url` 약관을 다시 읽고, 자동 접속 금지 조항이 생겼으면 그 항공사는 건너뛰고 사용자에게 알린다.
   - 검색 횟수는 항공사당 실행 1회에 왕복 기준 검색 몇 번(기준 일정 + ±`flex_days` 몇 개) 이내. 반복·대량 조회 금지.
   - 결과 화면에서 편명·출발/도착 시각·가격·포함 수하물을 읽어 `fares`에 `confidence: "page"`, `site_type: "airline"`으로 기록. `source_url`은 항공사 운임 검색 페이지 주소(개인정보·검색 파라미터가 없는 기본 URL).
   - 봇 차단 화면, CAPTCHA, 로그인 요구, 오류가 나오면 통과하려 하지 말고 그 항공사를 `failures`에 남긴다. 개인정보 입력, 좌석 선택 이후 단계, 결제 단계로 넘어가지 않는다.
   - 경유편(예: 도쿄→서울→방콕)은 연결편 검색 결과를 같은 방식으로 기록한다.
   - 사이트별 조작 요령은 `CLAUDE.md`의 "항공사별 브라우저 검색 요령"을 따른다.

5. **결과 저장**: `result-schema.md` 형식으로 `results_file`(= `<log_dir>/results.json`)에 JSON을 쓴다.

6. **반영·리포트**: `python -m fdf ingest <log_dir>`
   - 같은 폴더에 `fares.json`(검증·엔화 환산된 운임), `report.md`, `summary.json`이 생긴다. 특가·특가 URL·환율만 DB에 반영된다.
   - 출력의 `rejected`(거절 사유)를 확인한다. 형식 실수로 거절된 건은 `prepare`부터 새 폴더로 다시 진행할 수 있다(같은 폴더는 중복 반영 방지로 다시 ingest 불가). 조건 밖이라 거절된 건은 그대로 둔다.
   - 리포트만 다시 만들 때: `python -m fdf report <log_dir>`.
   - `search_log/`는 저장소에 커밋한다(사용자 결정). 커밋·push는 사용자가 요청할 때만.

7. **사용자에게 요약**: 리포트의 "최저가 TOP 5"를 총액 낮은 순으로 5건(왕복과 편도+편도 조합 통합, 각 순위의 항공편·일정·**구성 링크 전부**), 시간 조건이 있으면 그 내용과 "시각 미확인" 건수, 직항 vs 한국 경유, 일본/한국 사이트 가격차(있을 때만), 진행 중·곧 끝나는 특가, 조사 실패·거절 건수, 같은 조건의 이전 검색과의 비교(리포트에 있을 때), 리포트 파일(`<log_dir>/report.md`) 링크. 가격은 확인 시점 값이며 예약 전 공식 사이트 재확인이 필요하다고 덧붙인다.

## 특가 확인 절차 (운임 검색 없음)

등록 항공사(`config/airlines.toml`) **전체**의 진행 중·예정 특가와 과거 이력 기반 시기 예상을 알려 준다.

1. `python -m fdf sale-prepare` → `sale_log/<날짜시각>/`가 만들어진다. 출력의 `airlines`, `browser_allowed`, `known_sales`(`needs_recheck`), `known_sources`, `past_sales`, `results_file`을 기억한다(실행 전에 종료일이 지난 특가는 자동으로 "종료" 처리됨).
2. `known_sales` 중 `needs_recheck: true`를 출처에서 재확인 → `sale_rechecks`.
3. 항공사마다 진행 중·예정 특가를 찾는다(일본어·한국어 공식 사이트, 보도자료·뉴스). 출처 URL로 확인한 것만, 판매 기간(시작·종료 중 하나 이상)이 있는 것만 기록한다. 과거 특가도 출처가 있으면 기록해 이력을 늘린다.
   - 브라우저로 여는 것은 `browser_allowed` 항공사의 공식 특가 페이지만. 그 밖의 항공사는 웹검색 결과·공개 뉴스·보도자료로만 확인한다(약관 원칙 동일).
   - 노선과 무관한 항공사 전체 세일은 `route_key: "*"`, 특정 노선 세일은 `route_key: "TYO-BKK"`처럼 노선키를 넣는다(생략하면 `*`). 대상 노선 포함 여부를 모르면 `covers_route: null`.
   - 확인 못 한 항공사는 `failures`에 남긴다. 추정 기간·가격은 넣지 않는다(시기 예상은 리포트가 과거 이력으로 계산하며 "발표 아님"으로 표시).
4. `result-schema.md`의 `sales`/`sale_rechecks`/`sources`/`failures`만으로 `results_file`을 쓴다(`fares`는 넣지 않음 → 넣으면 거절).
5. `python -m fdf sale-ingest <log_dir>` → `report.md`·`summary.json` 생성. 리포트만 다시: `python -m fdf sale-report <log_dir>`.
6. 요약: 진행 중 특가(종료 7일 이내는 "곧 종료"), 발표된 예정 특가(시작 30일 이내는 "곧 시작"), 30일 이내 특가 가능성(과거 이력 기반 **예상**임을 명시, 근거 링크 포함), 확인 실패 항공사, 리포트 링크. 기준 일수는 `settings.toml` `[sales]`.
7. `sale_log/`도 저장소에 커밋한다(사용자 결정). 커밋·push는 사용자가 요청할 때만.

## 약관 판정 관리

- 원칙과 판정표는 `README.md`에 있다. 판정의 기준 데이터는 `config/airlines.toml`이다.
- 실행 중 약관 재확인(`terms_recheck: true`)이나 사이트 변화로 판정이 바뀌면, `airlines.toml`(판정·URL·확인일·요지)과 `README.md` 표를 **함께** 갱신하고 사용자에게 알린다.
- 금지·애매·확인 불가 항목 중 `terms_checked`가 180일을 넘은 곳이 있으면, 실행 요약 끝에 "재확인 필요" 목록으로 알린다(사용자가 원할 때만 재확인).
- 허용으로 바꾸는 판정은 약관 원문에서 자동 접속 금지 조항이 없음을 확인했을 때만 한다. 애매하면 바꾸지 않고 사용자에게 묻는다.

## 판단이 필요할 때

조건을 바꿔야 할 것 같으면(날짜 범위, 경유 허용 등) 스스로 바꾸지 말고 사용자에게 묻는다. 새 사이트나 도구가 무료인지·약관상 허용되는지 불확실하면 사용하지 말고 물어본다.
