---
name: flight-search
description: 설정된 노선(config/routes.toml)의 항공권 최저가와 항공사 특가를 무료 웹검색으로 조사해 DB에 기록하고 리포트를 만든다. 사용자가 /flight-search <route-id> 로 실행할 때 사용.
---

# flight-search

인자: 노선 id (예: `tokyo-bangkok`). 없으면 `config/routes.toml`의 노선 목록을 보여 주고 고르게 한다.

## 반드시 지킬 원칙

- 무료 도구만: WebSearch, WebFetch, 그리고 `python -m fdf`(표준 라이브러리 + 무료 환율 API). 유료 API·유료 서비스 사용 금지.
- 약관·저작권: `docs/search-method.md` 3절을 따른다. 자동 수집 금지 사이트의 검색 결과 페이지는 WebFetch로 반복 조회하지 않고 검색 엔진 요약만 참고(`confidence: "snippet"`). 본문·이미지는 저장하지 않는다.
- 지어내지 않는다: 출처 URL로 확인한 값만 기록한다. 확인 못 한 항공사·사이트는 `failures`에 남긴다. 추정 가격·추정 세일 기간을 넣지 않는다.
- 로그인, CAPTCHA, 예약·결제 진행 금지.

## 절차

1. **계획 받기**: 프로젝트 루트에서 `python -m fdf prepare --route <id>` 실행.
   - 오류(날짜 미설정, 기간 경과)면 사용자에게 알리고 `routes.toml` 수정 여부를 물은 뒤 멈춘다.
   - 출력의 `conditions`, `sample_depart_dates`, `airlines`, `known_sales`(`needs_recheck`), `known_sources`, `run_id`, `inbox_file`을 기억한다.

2. **특가 재확인**: `known_sales` 중 `needs_recheck: true`인 항목을 출처 URL에서 다시 확인 → `sale_rechecks`에 `confirmed` / `ended` / `not_found`로 기록.

3. **특가 조사** (`airlines`의 저가·대형 항공사 모두):
   - 각 항공사의 일본어·한국어 공식 사이트에서 진행 중·예정 특가를 찾는다. `known_sources`에 URL이 있으면 거기부터 본다.
   - 과거 특가 시기도 조사한다(공식 보도자료·뉴스로 출처가 있는 것만). 과거 건은 지난 날짜 그대로 넣으면 자동으로 `ended` 이력이 된다.
   - 확인한 특가 페이지 URL은 `sources`에 `ok: true`, 열리지 않은 기존 URL은 `ok: false`로 기록.
   - 특가가 이 노선(도쿄-방콕, 또는 한국 경유 구간)에 해당하는지 `covers_route`로 표시.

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
   - 한국 경유(대한항공)는 도쿄→서울→방콕 연결편 검색 결과를 같은 방식으로 기록한다.

5. **결과 저장**: `result-schema.md` 형식으로 `inbox_file` 경로에 JSON을 쓴다(`run_id`는 prepare 출력값).

6. **반영·리포트**:
   - `python -m fdf ingest <inbox_file>` → 출력의 `rejected`(거절 사유)를 확인. 형식 실수로 거절된 건만 고쳐서 새 run_id로 다시 반영할 수 있다. 조건 밖이라 거절된 건은 그대로 둔다.
   - `python -m fdf report --route <id>` → `reports/`에 저장.

7. **사용자에게 요약**: 최저가 후보 상위 3~5건(총액·항공편·출처), 직항 vs 한국 경유, 일본/한국 사이트 가격차(있을 때만), 진행 중·곧 끝나는 특가, 조사 실패·거절 건수와 리포트 파일 링크. 가격은 확인 시점 값이며 예약 전 공식 사이트 재확인이 필요하다고 덧붙인다.

## 약관 판정 관리

- 원칙과 판정표는 `README.md`에 있다. 판정의 기준 데이터는 `config/airlines.toml`이다.
- 실행 중 약관 재확인(`terms_recheck: true`)이나 사이트 변화로 판정이 바뀌면, `airlines.toml`(판정·URL·확인일·요지)과 `README.md` 표를 **함께** 갱신하고 사용자에게 알린다.
- 금지·애매·확인 불가 항목 중 `terms_checked`가 180일을 넘은 곳이 있으면, 실행 요약 끝에 "재확인 필요" 목록으로 알린다(사용자가 원할 때만 재확인).
- 허용으로 바꾸는 판정은 약관 원문에서 자동 접속 금지 조항이 없음을 확인했을 때만 한다. 애매하면 바꾸지 않고 사용자에게 묻는다.

## 판단이 필요할 때

조건을 바꿔야 할 것 같으면(날짜 범위, 경유 허용 등) 스스로 바꾸지 말고 사용자에게 묻는다. 새 사이트나 도구가 무료인지·약관상 허용되는지 불확실하면 사용하지 말고 물어본다.
