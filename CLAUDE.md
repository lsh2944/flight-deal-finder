# flight-deal-finder

웹검색으로 항공권 최저가와 항공사 특가를 찾아 기록·비교하는 프로젝트. 사용자가 원할 때 `/flight-search <route-id>` 스킬로 직접 실행한다(예약 자동 실행 없음: 사용자가 PC를 매일 켜지 않음).

## 최우선 원칙 (사용자 지정 중요사항)

- **무료 툴·API만 사용한다.** 유료 API, 유료 플랜, 과금이 생길 수 있는 서비스는 도입하지 않는다. 새 데이터 소스·라이브러리를 추가하기 전에 무료 여부와 약관을 확인하고, 불확실하면 사용자에게 먼저 묻는다.
- **저작권·약관 문제를 만들지 않는다.** 페이지 본문·이미지를 저장하지 않고 사실 정보(가격·날짜·편명·출처 URL·확인 시각)만 남긴다. 스크래핑을 금지하는 사이트는 자동 수집하지 않는다.
- Python은 표준 라이브러리만 쓴다(외부 패키지 설치 없음).

## 구조와 흐름

- `config/routes.toml`: 노선 조건(공항, 날짜, 경유 수 `max_stops`, 허용 경유지 `allowed_via`, 수하물 기준 등). 노선 추가·변경은 여기서만.
- `config/airlines.toml`: 노선별 확인 항공사. 특가 페이지 URL은 적지 않고, 실행 중 검증한 URL만 DB `sources`에 쌓는다(기억 기반 URL로 인한 오정보 방지).
- `config/settings.toml`: 보존·정리 기한, 시장 가격차 임계값, 환율 API.
- `docs/search-method.md`: 검색 방법·출처 우선순위·신선도 규칙. 스킬이 이 문서를 따른다.
- `.claude/skills/flight-search/`: 실행 절차(SKILL.md)와 결과 JSON 형식(result-schema.md).
- `fdf/` 패키지 (`python -m fdf <명령>`, 프로젝트 루트에서 실행):
  - `prepare --route ID`: 검색 계획(날짜 샘플, 항공사, 재확인할 특가, 알려진 특가 URL) 출력. 날짜 미설정이면 오류로 멈춘다.
  - `ingest FILE`: Claude가 쓴 결과 JSON 검증 → 환율 변환 → DB 저장 → 만료 정리. 처리한 파일은 `data/inbox/processed/`로 이동.
  - `report --route ID`: `reports/<route>-<날짜>.md` 생성.
  - `expire`: 만료 정리만 실행.
- 데이터: `data/fdf.sqlite` (fares, sales, sources, fx_rates, runs, rejections, failures).

## 함정·결정

- 무료 웹검색 요약으로는 특정 날짜 운임이 거의 안 나온다(2026-11-29 첫 실행에서 0건). 날짜별 운임은 앱 내장 브라우저로 항공사 공식 사이트를 직접 검색해 얻는다. 단, `airlines.toml`의 `browser_access = "allowed"`(약관에 자동 접속 금지 조항 없음) 항공사만 — 사용자 결정(2026-11-29): ZIPAIR·Thai VietJet·JAL·대한항공 4곳으로 시작. AirAsia는 약관상 명시 금지, Thai Airways·아시아나는 저장/복제 금지 조항으로 애매해 제외.
- 항공사별 브라우저 검색 요령(2026-11-29 확인):
  - ZIPAIR: 표시 통화는 쿠키로 유지된다(`/ko`를 한 번 열면 `/ja`에서도 KRW). 엔화로 보려면 메뉴(≡) 하단 통화 → JPY. 홈 → 도착지 BKK → 航空券を探す → 인원 → 날짜별 최저가 달력(아래로 스크롤해야 다음 달이 로드됨, 날짜 링크 aria-label에 가격). 편명은 화면에 나오지 않는다. 수하물은 패키지(Value: 30kg+좌석+기내식) 가격만 보인다.
  - JAL: `https://www.jal.co.jp/ja-jp/book.html` 폼(출발 東京 TYO, 도착 バンコク, 달력은 한 번에 두 달씩 이동 → 決定 → 検索). 결과 가격은 선택한 귀국편을 포함한 **왕복 합계**이며 세금·유류할증료 포함. 개인정보 입력 단계 전에 멈춘다.
  - 대한항공: 날짜 확인 버튼이 다이얼로그 하단 화면 밖에 있어 클릭 불가, 창 크기를 바꾸면 입력이 초기화됨 → 미해결.
  - Thai VietJet: 검색 폼 입력이 반영되지 않음, URL 파라미터(`departAirport` 등)도 폼에 채워지지 않음 → 미해결.
- WebFetch는 항공사 사이트 대부분에서 403·타임아웃이 난다. 약관 확인도 앱 내장 브라우저로 했다(접힌 섹션은 `innerText`에 안 잡히므로 `textContent`로 읽음).

- 가격은 엔화로 통일. 환율은 Frankfurter v2(`base=JPY`, 응답 rate는 1엔당 외화 → 1/rate로 변환). API 실패 시 `fx_max_age_days` 이내 저장 환율로 대체하고, 그마저 없으면 엔화 환산 없이 경고와 함께 저장(조용히 버리지 않음).
- 같은 편의 일본/한국 사이트 가격차는 `itinerary_key`(편도/왕복+날짜+편명들)가 같을 때만 비교한다. 편명이 하나라도 없으면 비교 대상에서 빠진다.
- 수하물 포함 여부를 모르는 가격은 총액(`total_jpy`)을 비워 두고 "수하물 요금 미확인"으로 별도 표시한다. 추정값을 넣지 않는다.
- 왕복은 `segments`(가는 편)와 `return_segments`(오는 편)를 나눠 각각 경유 수·경유지를 검증한다.
- 검색 결과 요약만 보고 얻은 가격은 `confidence = "snippet"`. 리포트에서 구분 표시하며, 예약 전 공식 사이트 재확인이 전제다.
- 시각 문자열에 시간대가 없으면 JST(+09:00)로 해석한다.

## 테스트

`python -m unittest discover -s tests` (프로젝트 루트에서). 네트워크 없이 돌도록 환율은 주입한다.
