# flight-deal-finder

웹검색으로 항공권 최저가와 항공사 특가를 찾아 기록·비교하는 프로젝트. 사용자가 원할 때 `/flight-search` 스킬로 직접 실행한다(예약 자동 실행 없음: 사용자가 PC를 매일 켜지 않음). 실행마다 출발지·도착지·날짜를 사용자에게 묻고 **매번 새로 검색**한다(사용자 결정 2026-11-29: 과거 운임 재사용 안 함, 결과는 `search_log/`에 보관만).

## 최우선 원칙 (사용자 지정 중요사항)

- **무료 툴·API만 사용한다.** 유료 API, 유료 플랜, 과금이 생길 수 있는 서비스는 도입하지 않는다. 새 데이터 소스·라이브러리를 추가하기 전에 무료 여부와 약관을 확인하고, 불확실하면 사용자에게 먼저 묻는다.
- **저작권·약관 문제를 만들지 않는다.** 페이지 본문·이미지를 저장하지 않고 사실 정보(가격·날짜·편명·출처 URL·확인 시각)만 남긴다. 스크래핑을 금지하는 사이트는 자동 수집하지 않는다.
- Python은 표준 라이브러리만 쓴다(외부 패키지 설치 없음).

## 구조와 흐름

- `config/routes.toml`: `[defaults]` = 매번 묻지 않는 기본 조건(경유 수 `max_stops`, 허용 경유지 `allowed_via`, 시간대, 수하물 등). 출발지·도착지·날짜(묻는 항목)는 넣으면 로드 오류. 실행 시 `--set`으로 그 실행만 덮어쓴다.
- `README.md`(영어, 2026-11-30 번역): 공개용 원칙(비영리·무료·약관 준수)과 약관 판정표·재확인 규칙·사용 방법. 판정이 바뀌면 `airlines.toml`과 함께 갱신(두 곳이 어긋나지 않게). **사용자가 보는 동작(리포트 표시·검색 절차·설정)을 바꾸면 같은 작업에서 README 사용 방법도 갱신한다**(사용자 기대 2026-11-30).
- `config/airlines.toml`: 노선키(도시 코드 `TYO-BKK` 형식)별 확인 항공사. **확정 명단이 아니라 참고 기록**(사용자 결정 2026-11-29): 스킬이 매 실행 웹검색으로 운항 항공사를 다시 확인해 추가·제외한다. 약관 판정은 항공사 단위로 모든 노선에 공유. 특가 페이지 URL은 적지 않고, 실행 중 검증한 URL만 DB `sources`에 쌓는다(기억 기반 URL로 인한 오정보 방지).
- `config/settings.toml`: 보존·정리 기한, 시장 가격차 임계값, 환율 API.
- `docs/search-method.md`: 검색 방법·출처 우선순위·신선도 규칙. 스킬이 이 문서를 따른다.
- `.claude/skills/flight-search/`: 실행 절차(SKILL.md)와 결과 JSON 형식(result-schema.md).
- `fdf/` 패키지 (`python -m fdf <명령>`, 프로젝트 루트에서 실행):
  - `prepare --key --name --origin --destination --depart [--depart-end] (--return | --one-way) [--adults N] [--set k=v]`(adults 기본 1): `search_log/<YYYYMMDD-HHMMSS>_<노선키>/` 생성 + `params.json` 저장 + 검색 계획 출력. 왕복 체류 박수 = (귀국일-출발일) ± `flex_days`.
  - `ingest <log_dir>`: 같은 폴더의 `results.json` 검증 → 환율 변환 → `fares.json`·`report.md`·`summary.json` 작성. 특가·특가 URL·환율만 DB 반영 + 만료 정리. `summary.json`이 있으면 중복 반영 거부.
  - `preview <log_dir>`: `results.json`을 검증해 `combo_top`(① TOP N)·`combo_threshold_jpy`(생략 기준)·`out_top`/`back_top`(입력 날짜 편도)·`verify_targets`(① 중 최종 확인 안 된 상위 `verify_top_n`)를 출력. 파일·특가 DB는 쓰지 않음(환율 캐시만). 리포트와 같은 `report.rank()` 계산.
  - `report <log_dir>`: 그 폴더의 리포트 재생성.
  - 직접 환승(사용자 결정 2026-12-01, `fdf/hub.py`): `results.json`의 `hub_legs`(한국 공항을 끼운 구간 편도 항공권 1장씩, 구간 out1=출발지→한국·out2=한국→목적지·back1·back2는 공항으로 판별)를 ingest가 `normalize_fares`(검증기만 `validate_hub_leg`, 중복 키에 구간 포함)로 정규화해 `hub_legs.json`에 따로 저장(`fares.json`·시장 가격차 비교에 섞이지 않게). 합성 편도(`hub_parts`·`hub_transfer`, id `hub-…`)는 **저장하지 않고** report·preview 때마다 `hub.combine`으로 계산해 기존 편도와 같은 후보에 넣는다. 구간 중복 건수는 summary `duplicates`에 합산. `prepare`의 `hub_routes`는 방향 없는 구간 노선키 2개(`TYO-SEL`·`SEL-BKK`, `hub.AIRPORT_CITY`로 ICN·GMP→SEL)별. AI가 두 항공권을 합산한 `fares`의 `self_transfer: true` 운임은 문서상 금지(검증은 옛 기록 호환으로 유지).
  - `expire`: 특가 만료 정리만 실행.
  - `sale-prepare` / `sale-ingest <dir>` / `sale-report <dir>`: 특가 확인 모드(`fdf/salewatch.py`). 등록 항공사 전체 대상, `sale_log/<YYYYMMDD-HHMMSS>/`에 `results.json`·`report.html`·`report.md`·`summary.json`. results에 `fares`가 있으면 거절. 리포트는 `salewatch.report_data()`(DB 읽기만) 하나에서 `render_md`·`render_html`로 같이 만든다(2026-11-30, 사용자 결정 — 두 형식 내용 불일치 방지). HTML은 `html_report.CSS` 재사용·외부 리소스 없음, http(s) URL만 링크. **report.md는 분리 전 구현과 바이트 동일**이 기준이라 `tests/test_core.py`의 `SALE_GOLDEN_MD`로 고정 — md 문구를 바꾸면 이 고정값도 함께 고친다.
- 특가 처리(검증·저장·재확인·URL 기록·환율)는 `fdf/sales.py` 하나를 두 모드가 공유한다. `sales.route_id`는 노선키 또는 `*`(항공사 전체 세일). 운임 검색은 자기 노선키와 `*`를 함께 본다.
- 특가 "가능성" 예상(`salewatch.predictions`): 종료된 특가의 판매 기간을 올해·내년 같은 날짜로 옮겨 오늘~`soon_start_days`와 겹치면 표시. 진행 중·예정 특가가 있는 항공사는 제외(실제 정보 우선). 발표가 아님을 리포트에 명시.
- 사용 흐름(사용자 결정 2026-11-29): 운임 검색 질문 끝에 "특가 현황도 같이?"를 묻고, 특가만 볼 때는 `/flight-search 특가`.
- 데이터: `search_log/`(실행별 파라미터·결과·리포트, 저장소에 커밋 — 사용자 결정), `data/fdf.sqlite`(sales, sources, fx_rates만. 구버전이 만든 fares·runs 등 테이블이 남아 있어도 사용 안 함, `.gitignore`). `reports/`는 구버전 산출물(새로 쓰지 않음). 로컬 DB의 `sales.route_id`는 2026-11-29에 `tokyo-bangkok` → `TYO-BKK`로 옮김(노선키 방식 전환).
- 리포트는 **그 실행의 운임만** 사용한다(과거 실행 혼입 없음). "같은 조건 이전 검색"(노선키·출발일 범위·편도/왕복·체류 박수·성인 인원 `adults`(없으면 1)가 모두 같은 `summary.json`)의 최저 총액과만 비교한다.

## 함정·결정

- 무료 웹검색 요약으로는 특정 날짜 운임이 거의 안 나온다(2026-11-29 첫 실행에서 0건). 날짜별 운임은 앱 내장 브라우저로 항공사 공식 사이트를 직접 검색해 얻는다. 단, `airlines.toml`의 `browser_access = "allowed"`(약관에 자동 접속 금지 조항 없음) 항공사만 — 사용자 결정(2026-11-29): ZIPAIR·Thai VietJet·JAL·대한항공 4곳으로 시작. AirAsia는 약관상 명시 금지, Thai Airways·아시아나는 저장/복제 금지 조항으로 애매해 제외. 한국 경유용 추가 확인(2026-11-29): 제주항공·이스타항공·Peach 허용, 트리니티항공(구 티웨이)은 매크로 사용 제한 조항으로 금지, 진에어·에어부산·에어서울은 Cloudflare 봇 차단으로 약관 확인 불가(차단 통과 금지). ANA는 2026-11-29 약관 확인 후 허용(사용자 결정, JAL·ZIPAIR와 같은 기준).
- 2026-11-29 TYO-BKK 2/6~2/9 조사 메모(가격 판단 근거, 다음 실행에서 우선순위 판단용): VietJet 왕복 ¥98,240(Eco, 위탁 수하물 별도)로 JAL ¥77,840보다 비쌈. 이스타 서울→방콕 2/6 ₩535,400(2/7 ₩355,400, 특가일 ₩205,400)이라 나리타↔인천과 조합해도 JAL보다 비쌈 → Peach 나리타↔인천도 검색 생략. 대한항공은 같은 날 편도 최저 ¥101,440·광고 왕복 최저 약 ¥112,000부터라 마지막 단계 해결을 보류. 날짜가 바뀌면 이 판단도 다시 해야 한다.
- 항공사별 브라우저 검색 순서(ZIPAIR·JAL·대한항공·Thai VietJet)와 토큰 절약 공통 규칙은 `.claude/skills/flight-search/airline-recipes.md`(2026-11-30 CLAUDE.md에서 단계 목록으로 이전 — 매 세션 읽히는 CLAUDE.md를 줄이고, 브라우저 검색 때만 읽음). 새 요령은 그 파일에 적는다.
- 비교·여행사 사이트 약관 판정(2026-11-29, 브라우저 자동 검색 사용 가능 여부):
  - 명시적 금지: Google Flights(약관이 robots.txt 위반 자동 접근 금지 + robots가 `/travel/flights/search` 차단), Skyscanner, Kayak, 호텔스컴바인(Kayak 그룹).
  - 애매: Trip.com(약관엔 자동 접속 금지 없음·개인 비상업만 허용, 그러나 robots.txt가 `/flights/showfarefirst*` 등 검색 결과 경로 차단).
  - 확인 불가: Expedia(약관 페이지에서 CAPTCHA, 통과하지 않음).
  - **Booking.com: 명시적 금지(2026-11-30 정정).** 11/29 판정("영리 목적만 금지")은 오독. A15.2가 "Whether or not you have a commercial purpose" 로봇·자동 수단·**브라우저를 조작하는 AI 비서(AI-powered assistants)**의 접근을 서면 허가 없이 금지(현행 2025-09-15판, 2026-12-10 시행판도 동일). 사용하지 않는다. 11/29 평가(`docs/evaluation-2026-11-29.md`)는 오독 상태에서 수행된 기록으로만 남긴다. 그때 관측: 같은 JAL 편 공식 ¥77,840 vs Booking.com ¥157,181(1회 관측, 일반화 금지).
  - 2026-11-30 OTA 재확인(약관·robots.txt): 명시적 금지에 Agoda(Booking.com과 같은 AI 비서 금지 문구)·마이리얼트립(무단 스크래핑 금지 고지, 항공 도메인 robots 전체 차단)·네이버 항공권(robots.txt가 AI 학습·RAG 봇 금지, 약관 본문은 도구 차단으로 미확인) 추가. 애매에 Kiwi.com·skyticket·에어트립 추가. Skyscanner·Expedia 원문은 캡차·429로 미열람(검색 요약상 금지). **사용자 결정(2026-11-30): OTA·비교 사이트의 AI 자동 검색은 쓰지 않는다**(I6). 판정표는 README.
  - 큰 사이트들은 GDS·NDC·제휴 계약으로 데이터를 받는다.
- Travelpayouts(Aviasales) Data API(2026-11-29 확인): 가입 후 토큰만 있으면 "제한 없이" 이용 가능, 요금 언급 없음. Aviasales 사용자가 최근 48시간~7일에 검색한 **캐시 가격**(실시간 아님). `/aviasales/v3/prices_for_dates`에 origin·destination·날짜·`direct`·`market`·`currency` 지정, 응답에 항공사·편명·가격·환승 수. 제휴 약관의 목적은 제휴 프로그램 홍보(자기 사이트에서 정보 제공 권장)라 개인 가격 조사만 하는 용도는 명시 금지는 없지만 본래 용도 밖(애매). 프로그램별 세부 규칙은 로그인 후 대시보드에서만 보임(미확인). 도입하면 토큰은 저장소에 넣지 않는다. → **사용자 결정(2026-11-29): 도입하지 않음.** 다시 제안하지 말 것(사용자가 먼저 꺼내면 재검토).
- **무료 항공권 가격 API 조사(2026-12-01, 결론: 쓸 수 있는 것 없음 — 같은 조사를 반복하지 말 것).** "무료 + 약관상 개인 자동 조회 가능"을 둘 다 만족하는 공식 API가 없다. 상황이 바뀌었다는 새 근거(새 서비스 출시·약관 변경 소식)가 있을 때만 그 항목만 재조사한다.
  - Amadeus Self-Service: 2026-07-17 셀프서비스 종료, 기업용은 IATA/ARC 인증·계약 필요(2차 출처: dev.to/ishemah, medium.com/@apihiver — 개발자 사이트 배너 인용).
  - Kiwi Tequila: 신규 셀프 가입 중단, 초대 파트너만. Skyscanner: 승인 파트너만(RapidAPI의 "Skyscanner API"는 제3자 스크래핑 재판매 → 약관 원칙 위반).
  - Duffel: 무료 요금제 없음. 검색은 예약 1건당 1,500회까지만 무료, 초과분 $0.005/회 → 예약 없이 쓰면 사실상 유료 + 회사 계정 필요(duffel.com/pricing).
  - SerpApi: 월 250회 무료지만 Google Flights를 대신 조회하는 서비스 → Google Flights 명시적 금지 판정과 충돌.
  - Ignav: 1,000회 무료 후 $2/1000회(ignav.com/pricing). 데이터 출처·이용 약관 미확인, 문서에 Booking.com Flights API 페이지가 있어 Booking.com(명시적 금지) 데이터로 추정(추측) → 애매 + 과금 위험.
  - Travelpayouts: 위 항목(사용자 결정으로 미도입).
  - 남은 무료 경로는 대부분 Google·Skyscanner·Booking.com 재판매라 원칙과 충돌. 대안으로 제안한 방향: 사람이 메타서치를 직접 보고(사람의 브라우저 열람은 자동 접근 아님), 도구는 공식 사이트 총액 검증·직접 환승 조합·특가 추적을 맡음(미결정, 2026-12-01 사용자가 검색 중단 후 리포트만 남김).
- VSCode 확장 세션에는 앱 내장 브라우저(`mcp__Claude_Browser__*`)가 없다. 사용자 결정(2026-11-30): 그때는 Playwright MCP로 같은 레시피를 수행한다(약관 판정은 도구와 무관하게 동일 적용). Playwright 스냅샷·스크린샷은 `/Users/leeseunghak/project/.playwright-mcp/`(Git 밖)에 쌓인다.
- 2026-11-30 이 Mac에서 `python -m fdf preview/ingest`의 환율 API(Frankfurter)가 `SSL: CERTIFICATE_VERIFY_FAILED`로 실패했다. 원인(2026-12-01 확인): PATH의 `python3`가 CA 파일이 없는 다른 프로젝트 venv(`車両ステータス(ADAM)_20261008/.venv`)를 가리킴. 우회: 명령마다 `SSL_CERT_FILE=/etc/ssl/cert.pem python3 -m fdf ...`(설치·파일 변경 없이 동작 확인).
- WebFetch는 항공사 사이트 대부분에서 403·타임아웃이 난다. 약관 확인도 앱 내장 브라우저로 했다(접힌 섹션은 `innerText`에 안 잡히므로 `textContent`로 읽음).

- 가격은 엔화로 통일. 환율은 Frankfurter v2(`base=JPY`, 응답 rate는 1엔당 외화 → 1/rate로 변환). API 실패 시 `fx_max_age_days` 이내 저장 환율로 대체하고, 그마저 없으면 엔화 환산 없이 경고와 함께 저장(조용히 버리지 않음).
- 같은 편의 일본/한국 사이트 가격차는 `itinerary_key`(편도/왕복+날짜+편명들)가 같을 때만 비교한다. 편명이 하나라도 없으면 비교 대상에서 빠진다.
- 수하물 포함 여부를 모르는 가격은 총액(`total_jpy`)을 비워 두고 "수하물 요금 미확인"으로 별도 표시한다. 추정값을 넣지 않는다.
- 수하물은 "포함/미포함"이 아니라 허용량(`baggage_allowance`: 위탁 kg·개수, 기내 kg)으로 기록·표시한다(사용자 요청 2026-11-29). 허용량이 있으면 포함 여부는 허용량으로 판정하고, 위탁 kg가 `baggage_kg`보다 적으면 경고(포함으로는 계산). 리포트 "조건" 열 = 확인 단계(최종 확인/검색 화면/검색 요약)·운임 등급·수하물·변경/환불. 같은 총액이면 최종 확인(`confidence: "final"`)이 위.
- 왕복은 `segments`(가는 편)와 `return_segments`(오는 편)를 나눠 각각 경유 수·경유지를 검증한다.
- 검색 결과 요약만 보고 얻은 가격은 `confidence = "snippet"`. 리포트에서 구분 표시하며, 예약 전 공식 사이트 재확인이 전제다.
- 시각 문자열에 시간대가 없으면 JST(+09:00)로 해석한다.
- 출발·도착 시간대(`routes.toml`의 `out_/back_` × `depart_/arrive_window`)는 **리포트에서만** 거른다(`fdf/timefilter.py`, 사용자 결정 2026-11-29). ingest는 시간과 무관하게 저장하므로 조건을 바꿔도 재검색이 필요 없다. 비교는 세그먼트에 적힌 현지 시각 그대로(시간대 변환 없음). 시각을 모르는 운임은 "시각 미확인" 표로 따로 보이고, 조건 밖은 건수만 표시. 왕복 운임의 세그먼트는 목적지 도착까지를 가는 편으로 나눈다(`split_legs`).
- 경로 표시(사용자 요청 2026-11-30, `report.route_mark`·`_schedule`): 직항 `✅ 직항`, 환승 `🔁 환승(ICN)`(가는/오는 편 경유가 다르면 편별 표기), 직접 환승은 `⚠ 별도 발권`. 환승편 일정은 구간별 시각과 `ICN 대기 N시간M분`(같은 공항 현지 시각 차, 모르면 "미확인"). preview 출력의 `path`도 같은 표시. 목적은 추천 목록에서 직항/환승을 바로 구별하는 것(순위·총액 계산에는 영향 없음).
- 달력 하한 생략(사용자 결정 2026-11-30, 토큰·시간 절감; 같은 날 편도 조합 개편으로 기준 변경): 기준은 `preview`의 `combo_threshold_jpy`(① 추천 조합 5위 총액, 5건 미만이면 null=생략 안 함). 왕복은 달력 하한×N ≥ 기준, 편도는 (그 항공사 편도 달력 1인 최저×N) + (반대 방향 확정 편도 최저, `pair_total_jpy`) ≥ 기준이면 상세 검색 생략(반대 방향 확정 편도가 없으면 생략 안 함). `pruned.category`는 round/out/back(옛 direct/via는 표시만), `pair_total_jpy`는 왕복 노선의 out/back에만 허용(그 외·편도 노선은 그 항목만 거절)·N명 합계라 ×N 하지 않음. 편도 노선은 편도 달력 1인 최저×N ≥ 기준이면 category out으로 생략. 리포트의 ⚠ 판정은 out/back을 이번 실행의 입력 날짜 반대 방향 확정 편도 최저로 다시 계산(저장값은 당시 근거로 표시). `results.json`의 `pruned` → `validate_pruned`·`ingest.normalize_pruned` → `summary.json`의 `pruned`. `sample_dates`는 간격을 올림 계산해 최대 6개. 직접 환승 구간 생략은 category `out1/out2/back1/back2`(2026-12-01): 하한 = 구간 달력 1인 × N + `pair_total_jpy`(같은 방향 다른 구간 확정 최저 + 반대 방향 확정 편도 최저, 편도 노선은 다른 구간만, N명 합계라 ×N 안 함). 리포트 재계산은 이번 실행 값(`hub.leg_best` — 시간 조건으로 거르지 않음, 하한이 낮아지는 안전 쪽 — + 합성 편도 포함 반대 방향 최저)으로 하고, 값이 없으면 저장값으로 대신하지 않고 ⚠. 편도 노선의 back1/back2 기록은 거절. 구간 검색은 SKILL 4-1b(구간마다 달력 싼 순 최소 3곳 필수 상세 검색 + 나머지는 하한 규칙, 진행 중 특가가 확인된 항공사는 달력 반영 확인 전 생략 금지).
- 입력 검증(2026-11-30): `results.json`의 형식 오류(항목이 객체가 아님, 구간이 문자열, NaN·무한대, 개수가 소수 등)는 그 항목만 거절하고 실행은 계속한다(`validate.as_items`·`failures_of`, ingest·sales 루프의 TypeError 등 안전망). 최상위가 객체가 아니면 `summary.json`을 쓰기 전에 중단(고쳐서 같은 폴더로 재실행 가능). 같은 편·가격 중복은 먼저 온 것이 아니라 확인 단계가 높은 기록(같으면 나중 관측)을 남기고, 수하물 허용량이 다르면 경고.
- 운항 항공사 확인 재사용(사용자 결정 2026-11-30): 같은 노선키에서 `settings.toml [search] carrier_recheck_days`(30일) 안에 확인한 실행이 있으면 `prepare`의 `carrier_check.needed=false`. 판정 근거는 `search_log/*/summary.json`의 `carriers_checked_at`(results.json `carrier_check.checked=true` + 출처 URL 1개 이상일 때만 기록). DB가 아니라 커밋되는 로그에서 찾으므로 다른 PC에서도 같다. 약관 재확인·특가 조사는 이 예외에 포함되지 않는다. **재사용은 기록의 확인 범위 ≥ 이번 범위일 때만**(사용자 결정 2026-12-01, `prepare.last_carrier_check(..., max_stops)`): 본 노선 기록의 범위 = 그 실행 `params.json`의 `max_stops`(읽을 수 없으면 0 = 직항만), 구간 기록 `summary.hub_carriers_checked[key].at`은 범위 0. 그래서 직항만 확인한 기록은 경유 허용 검색에서 재확인하고, 구간 키 확인(범위 0으로 조회)은 본 노선·구간 기록을 모두 쓴다.
- 리포트 구성(사용자 결정 2026-11-30, 같은 날 직항/경유 구분판을 교체): 상단(입력 날짜만) ① 추천 조합 TOP `top_n`(확정 가격만, 왕복 + 항공사 무관 편도 2장 조합, 편도 2장은 '⚠ 항공권 2장'), ② 출국·③ 귀국 편도 TOP `direction_top_n`(편도 상세 + `fare_basis: one-way` 달력 ≈ 행, 왕복 운임·round-split 제외, 같은 항공사·날짜 상세가 있으면 달력 행 제외). 하단(±flex, 입력 날짜 포함) ④ 최저 조합 TOP `top_n`(● 확정 + ≈ 달력 추정 총액순, 같은 날짜·구성은 확정 우선, 확정 최저 1건은 항상 포함, ●도 ±flex 표시 범위 안만, 시간 조건 밖으로 확인된 확정·편도 상세가 있는 조합/항공사·날짜는 ≈를 만들지 않음 — 2026-12-01 리뷰 반영), ④는 2026-12-01부터 목록이 아니라 **표**: 순위·상태(● 확정+확인 단계 / ≈ 추정)·출국편·귀국편(현지: 날짜·편명·경로(경유 공항 포함)·시각·다른 날 도착, 달력 방향은 "편명·시각 미확인", 편도 노선은 귀국편 칸 없음)·총액·입력 날짜 1위 대비·구성·링크. 행 데이터는 `report._neighbor_table`/`_neighbor_row` 하나에서 만들어 md(`_md_neighbor`)와 HTML(`html_report._neighbor`)이 공유한다(두 형식 불일치 방지). ⑤ 날짜별 편도 TOP `direction_top_n`(HTML은 `<details>`, 입력 날짜만 열림). 편도 노선은 ③ 없음. 계산은 `views.build`(입력 날짜 = 출발 범위 안 + `return_date_base` 귀국, 없으면 체류 범위), 문구는 report/html_report 공통 함수. 예약 링크는 `booking_url` 없으면 `source_url`. **calendar `fare_basis`**: one-way(편도 운임 달력, 항공사 섞어 조합 가능) / round-split(왕복 화면의 방향별 금액, 같은 항공사끼리만) — 없으면 round-split(옛 기록 포함). 달력 `airline`은 운임 구간 carrier 코드(예: ZG). **함정:** 왕복 검색 화면의 방향별 금액을 편도 운임으로 기록하면 단독으로 살 수 없는 가격이 추천에 섞인다(11/29 BKK 로그의 ZG '편도'가 그 의심 사례). 직접 환승 합성 편도(2026-12-01)는 ①②③⑤와 ④의 ●에 들어가고 ④ ≈ 추정의 확정 상대로도 쓰인다(사용자 결정). 구간 항공권으로는 ≈를 만들지 않고 구간 달력은 `calendar`에 기록하지 않는다. 같은 항공사 달력 행을 지우는 근거에는 쓰지 않는다. 구성 표시는 실제 장수(`views.tickets_mark`, `⚠ 항공권 N장`), 2구간이 다른 날이면 날짜 표시(`report._hub_text`·`hub_date_note`). 같은 편명·날짜 조합은 1건만(`hub._dedupe`: 총액 있음 > 낮은 총액 > 확인 단계 > 순서, 편명 누락 조합은 제외). **함정:** 표시 코드는 `report.tickets()`/`cand_tickets()`로 `hub_parts`를 펼쳐야 한다 — `p['site']`·`link_of(p)`를 직접 쓰면 첫 항공권만 보인다.
- 체류 범위(`prepare.build_params`, 2026-11-30 수정): 출발일이 범위면 `stay_min` = 귀국일 − 마지막 출발일 − flex, `stay_max` = 귀국일 − **첫** 출발일 + flex(이전엔 마지막 출발일만 기준이라 이른 출발 일정이 거절됨).
- 최소 환승 시간(사용자 결정 2026-12-01, 11-30의 "적용 안 함" 결정을 이 범위에서 변경): `min_connection_min`(같은 공항, 180)과 `min_connection_airport_change_min`(같은 도시 공항 이동 GMP↔ICN, 300, "공항 이동 필요" 경고)은 **직접 환승 조합(`hub_legs`)에만** 쓴다. 한 장짜리 경유 항공권과 `fares`의 `self_transfer` 운임에는 쓰지 않는다(대기 시간 표시만). 다른 도시 공항끼리(PUS↔ICN)는 조합하지 않는다. 대기 ≤ `max_layover_hours`(24, 서울 1박 기준도 이것으로 통일). 2구간 출발은 1구간 **도착일**(현지) 당일~다음 날, 그래서 2구간 검증·prepare 검색 날짜는 1구간 날짜 범위 +2일까지(`hub.SECOND_LEG_EXTRA_DAYS`, 야간편 대비). 시각은 현지 시각 비교, 시간대가 붙은 값은 +09:00으로 변환, 날짜만 있으면 시각 없음 → 조합하지 않고 리포트에 건수 표시. 조건 밖 건수는 위 날짜 범위 안의 쌍만 센다. `hub_legs` 항목의 `return_segments`는 거절.
- `summary.json`의 `best_total_jpy`(이전 검색 비교용)는 날짜 구별 없는 검색 범위 전체 최저. "이전 검색"은 폴더명 실행 시각(`YYYYMMDD-HHMMSS`)이 현재보다 이른 실행만 본다(2026-11-30, 나중 실행이 섞이던 버그 수정). 옛 search_log는 실행 당시 리포트를 유지하고(사용자 결정), 새 형식 확인은 scratchpad 사본에서만 `fdf report`를 돌린다.
- 성인 인원(사용자 결정 2026-11-30): 성인만 지원(소아·유아 미지원, 확장 대비로 필드는 `adults` 하나). `Route.adults`는 `ASKED_FIELDS`라 `[defaults]`에 넣을 수 없고, 옛 params/summary는 1명으로 본다. `make_route`도 1 이상 정수 검사(손으로 고친 params의 0 나누기 방지, 사용자 승인). 항공사 사이트를 N명으로 검색해 `fares[].price`·`baggage_fee`는 **N명 합계**로 적는다(1인 × N 계산 금지 — 남은 좌석 N석 미만 편이 섞이는 것을 막음). 운임 `adults`가 실행과 다르면 그 건만 거절, 누락은 1명 실행일 때만 허용. `calendar`·`pruned.lower_bound`는 **1인 기준**: 달력은 `views.calendar_legs`가 렌더링 때 × N, pruned는 `ingest.normalize_pruned`가 × N 해서 summary `lower_jpy`에 저장(리포트에서 다시 곱하면 N² — 함정). 달력이 N명 합계로 보이면 ÷N, 판단 불가면 기록하지 않는다(SKILL 4-1). `target_price_jpy`는 합계와 비교, 2명 이상이면 TOP N·상세·카드에 1인 금액(합계÷N) 병기.

## 테스트

`python -m unittest discover -s tests` (프로젝트 루트에서). 네트워크 없이 돌도록 환율은 주입한다.
