# 결과 JSON 형식

`prepare`가 만든 `<log_dir>/results.json`에 쓰고 `python -m fdf ingest <log_dir>`로 반영한다. 검색 조건(공항·날짜·경유 등)은 같은 폴더의 `params.json`이 기준이며 여기에는 쓰지 않는다. 시각에 시간대가 없으면 JST로 해석한다. 검증 규칙은 `fdf/validate.py`가 기준이다.

```json
{
  "run_started_at": "2026-11-29T10:00:00+09:00",

  "fares": [
    {
      "market": "JP",                     // JP | KR | TH | OTHER  (판매 사이트의 나라)
      "site": "ZIPAIR 공식(일본어)",
      "site_type": "airline",             // airline | ota | metasearch | news
      "source_url": "https://...",        // 필수
      "source_date": "2026-11-28",        // 출처에 적힌 게시·갱신일(알 때만). 14일 넘으면 거절
      "observed_at": "2026-11-29T10:20:00+09:00",
      "confidence": "page",               // final = 개인정보 입력 직전 최종 금액 화면 / page = 검색 결과 화면 / snippet = 검색 결과 요약만
      "trip": "round",                    // round | one-way (one-way 는 사이트의 편도 검색 결과만. 왕복 화면 안의 방향별 금액은 기록 금지)
      "depart_date": "2027-02-10",
      "return_date": "2027-02-15",        // round 일 때 필수
      "segments": [                       // 가는 편 (one-way 오는 편이면 BKK→NRT 처럼 역방향)
        {"carrier": "ZG", "flight_no": "ZG51", "from": "NRT", "to": "BKK",
         "depart": "2027-02-10T17:00", "arrive": "2027-02-10T22:00"}   // 시각은 알 때만
      ],
      "return_segments": [                // round 일 때 필수
        {"carrier": "ZG", "flight_no": "ZG52", "from": "BKK", "to": "NRT"}
      ],
      "price": 52000,                     // 표시 통화 그대로 (전체 일정·성인 N명 총액. 1인 금액 × N 계산 금지, 화면 합계)
      "adults": 1,                        // 이 운임을 검색한 성인 수(N). params.json 의 adults 와 다르면 그 운임만 거절. 생략은 성인 1명 실행만 허용
      "currency": "JPY",                  // JPY | KRW | THB | USD | MYR
      "price_includes": {"checked_bag": false, "taxes": true},
      "baggage_fee": 9000,                // 전체 일정·탑승객 전원 수하물 요금 합계(같은 통화). 모르면 null
      "baggage_allowance": {"checked_pieces": 2, "checked_kg": 23, "carry_on_kg": 7},
                                          // 선택. 화면에 나온 허용량. 위탁 없음은 checked_pieces: 0. 적으면 price_includes.checked_bag 보다 우선
      "fare_brand": "Economy Special",    // 선택. 운임 등급 이름(Eco, Standard, Saver 등)
      "change_fee": 10000,                // 선택. 변경 수수료(숫자=엔, 0=무료) 또는 문자열("차액만", "불가")
      "refund": "불가",                    // 선택. 환불 수수료(숫자) 또는 문자열("불가", "바우처")
      "self_transfer": false,             // 서로 다른 항공권을 직접 이어 타는 조합이면 true(이전 방식·호환용. 한국 공항 직접 환승은 새로 hub_legs 에 구간별로 기록)
      "booking_url": "https://...",       // 선택: 날짜·노선이 들어간 예약 URL(그 검색 결과가 열리는 것을 확인한 경우만, 개인정보 없음). 없으면 source_url 이 예약 링크
      "sale_id": "zg-2026-12-sale"        // 특가 운임이면 sales 의 sale_id, 아니면 null
    }
  ],

  "hub_legs": [
    // 한국 공항 직접 환승용 구간 항공권(편도 1장씩). 조합은 리포트가 한다(AI가 합산하지 않음). prepare 의 hub_routes 가 있을 때만.
    // 항목 규칙은 fares 와 같다(필수 항목·성인 N명 합계 price·adults·baggage_fee·baggage_allowance·confidence·booking_url 등).
    // 다른 점: trip 은 "one-way" 만, return_segments 는 넣지 않음(비어 있지 않으면 그 항목만 거절). 구간 종류는 공항으로 자동 판별
    //   out1 = 출발지→한국(allowed_via) / out2 = 한국→목적지 / back1 = 목적지→한국 / back2 = 한국→출발지(편도 노선은 out1·out2만).
    // 날짜: 1구간(out1/back1)은 그 방향의 기존 범위, 2구간(out2/back2)은 +2일까지(한국에서 하룻밤).
    // 구간 항공권 자체의 경유 수 + 1(한국 직접 환승)이 max_stops 를 넘으면 거절. allow_self_transfer=false·allowed_via 빈 값이면 모두 거절.
    // 시각(depart/arrive, 현지 시각)은 조합 판단에 필수에 가깝다: 1구간 도착·2구간 출발 시각이 없으면 조합하지 않고
    //   리포트에 "시각 미확인으로 조합하지 못한 구간 항공권 N건"으로 표시한다. 시각 형식이 틀리면 그 항목만 거절.
    // 조합 조건(리포트): 같은 공항 환승 ≥ min_connection_min(180분), 공항 이동(예: GMP→ICN) ≥ min_connection_airport_change_min(300분),
    //   대기 ≤ max_layover_hours(24시간), 2구간 출발은 1구간 도착일 당일~다음 날(야간편이면 1구간 날짜 +2일까지). 다른 도시 공항끼리(예: PUS 도착 → ICN 출발)는 조합하지 않음.
    //   시각은 날짜만("T" 없음)이면 시각 없음으로 보고, 시간대가 붙어 있으면 +09:00 으로 바꿔 비교한다.
    //   편명·날짜가 모두 같은 조합은 총액 최저 1건만(총액 있는 쪽 > 싼 쪽 > 확인 단계 높은 쪽). 편명이 하나라도 없으면 중복 판정하지 않음.
    //   수하물 요금을 모르는 구간이 있으면 조합 총액도 비교 불가(수하물 요금 미확인 표).
    // 왕복 검색 화면 안의 방향별 금액은 여기에도 기록 금지(편도 검색 결과만). 일본/한국 사이트 가격차 비교에는 쓰이지 않는다.
    {
      "market": "JP", "site": "Peach 공식(일본어)", "site_type": "airline", "source_url": "https://...",
      "observed_at": "2026-11-29T10:30:00+09:00", "confidence": "page", "trip": "one-way",
      "depart_date": "2027-02-10",
      "segments": [{"carrier": "MM", "flight_no": "MM807", "from": "NRT", "to": "ICN",
                    "depart": "2027-02-10T08:00", "arrive": "2027-02-10T10:40"}],
      "price": 12000, "adults": 1, "currency": "JPY",
      "price_includes": {"checked_bag": false, "taxes": true}, "baggage_fee": 4000,
      "baggage_allowance": {"checked_pieces": 0, "carry_on_kg": 7}
    },
    {
      "market": "KR", "site": "제주항공 공식(한국어)", "site_type": "airline", "source_url": "https://...",
      "observed_at": "2026-11-29T10:40:00+09:00", "confidence": "page", "trip": "one-way",
      "depart_date": "2027-02-10",
      "segments": [{"carrier": "7C", "flight_no": "7C2201", "from": "ICN", "to": "BKK",
                    "depart": "2027-02-10T18:30", "arrive": "2027-02-10T22:30"}],
      "price": 210000, "adults": 1, "currency": "KRW",
      "price_includes": {"checked_bag": true, "taxes": true}, "baggage_allowance": {"checked_kg": 15, "carry_on_kg": 10}
    }
  ],

  "hub_carrier_check": [
    {"key": "TYO-SEL", "source_urls": ["https://..."]}
    // 선택. 구간 노선키(prepare hub_routes[].key — 방향 없는 2개, 예: TYO-SEL·SEL-BKK)의 운항 항공사를 이번 실행에서
    //   웹검색으로 확인했으면 기록(출처 URL 1개 이상 필수). 이 기록은 같은 키를 max_stops≥1 본 노선으로 검색할 때는 재사용되지 않는다.
    // hub_routes[].carrier_check.needed 가 false 인 구간 노선키는 넣지 않는다. 이번 실행의 구간 노선키가 아니면 그 항목만 거절.
  ],

  "sales": [
    {
      "sale_id": "zg-2026-12-sale",       // 항공사코드-연월-짧은이름 처럼 고유하게
      "airline": "ZG",
      "name": "특가 이름(사실 정보만, 홍보 문구 복사 금지)",
      "market": "JP",
      "sale_start": "2026-11-25",         // sale_start, sale_end 중 하나는 필수
      "sale_end": "2026-12-02",
      "travel_start": "2027-01-10",
      "travel_end": "2027-03-31",
      "route_key": "TYO-BKK",             // 선택. 노선 무관 항공사 전체 세일은 "*". 생략 시 운임 검색은 그 실행의 노선키, 특가 확인은 "*"
      "covers_route": true,               // 이 노선 포함 여부. 모르면 null
      "from_price": 12000, "currency": "JPY",   // 편도 최저가 등 공지된 값. 모르면 null
      "source_url": "https://...",
      "official": true,                   // 항공사 공식 출처인지
      "verified_at": "2026-11-29T10:05:00+09:00"
    }
  ],

  "sale_rechecks": [
    {"sale_id": "...", "result": "confirmed", "checked_at": "2026-11-29T10:06:00+09:00"}
    // result: confirmed(아직 진행 중) | ended(종료 확인) | not_found(출처에서 확인 불가 → 삭제)
  ],

  "sources": [
    {"url": "https://...", "airline": "ZG", "market": "JP", "kind": "sale_page", "ok": true}
    // kind: sale_page | fare_calendar | press.  ok:false 면 실패 횟수 +1
  ],

  "carrier_check": {"checked": true, "source_urls": ["https://..."]},
  // 이번 실행에서 운항 항공사를 웹검색으로 확인했으면 checked:true + 출처 URL(1개 이상 필수).
  // prepare 의 carrier_check.needed 가 false 여서 확인을 생략했으면 이 항목을 넣지 않는다.

  "calendar": [
    {"airline": "ZG", "direction": "out", "date": "2027-02-10", "price": 50360, "currency": "JPY", "stops": 0,
     "fare_basis": "one-way", "taxes_included": true, "bag_included": false, "source_url": "https://www.zipair.net/ja"}
    // 주변 날짜 비교용 운임 달력의 날짜별 최저가(편도 1방향, 성인 1인 기준). direction: out(가는 날) | back(오는 날), stops: 0 직항 | 1 경유.
    // airline 은 fares 구간의 carrier 와 같은 항공사 코드(예: ZG, 이름 금지. 같은 항공사·날짜의 편도 상세가 있으면 리포트가 달력 행을 빼는 데 씀).
    // fare_basis: one-way = 편도 검색 화면의 달력(다른 항공사와 조합 가능, 출국·귀국 편도 표(②③⑤)에 ≈ 행으로 표시)
    //           | round-split = 왕복 검색 화면 안의 방향별 금액(단독 구매 불가, 같은 항공사의 round-split 끼리만 조합).
    //   생략·null 은 round-split 로 취급(이전 기록 포함). 그 밖의 값은 그 항목만 거절.
    // 리포트는 이 1인 가격 × 성인 N명으로 운임 총액과 비교해 "④ 주변 날짜 포함 최저 조합"의 ≈ 추정(같은 날짜·같은 구성(항공사)의 확정이 있으면 제외, ≈만으로 채워지면 마지막 줄은 가장 싼 확정)을 만든다. 추천 조합 TOP 5 에는 들어가지 않는다.
  ],

  "pruned": [
    {"airline": "Eastar Jet", "dates": "2027-02-06 / 2027-02-09", "lower_bound": 410800, "currency": "KRW",
     "best_total_jpy": 77840, "source_url": "https://...", "note": "가는 날+오는 날 달력 최저 합", "category": "round"},
    {"airline": "AK", "dates": "2027-02-06", "lower_bound": 30000, "currency": "JPY", "pair_total_jpy": 52000,
     "best_total_jpy": 77840, "source_url": "https://...", "note": "편도 달력 + 오는 편 확정 편도 최저", "category": "out"},
    {"airline": "7C", "dates": "2027-02-10", "lower_bound": 180000, "currency": "KRW", "pair_total_jpy": 61000,
     "best_total_jpy": 77840, "source_url": "https://...", "note": "SEL-BKK 달력 + out1 확정 최저 + 오는 편 확정 편도 최저", "category": "out2"}
    // 달력 최저가(하한)가 그 시점 기준 총액(best_total_jpy = preview 의 combo_threshold_jpy, 추천 조합 TOP 5 의 5위) 이상이라
    // 상세 검색을 생략한 항공사·날짜. category: round(왕복 상세 검색) | out(가는 편 편도 상세 검색) | back(오는 편 편도 상세 검색)
    //   | out1 | out2 | back1 | back2 (직접 환승 구간 항공권의 상세 검색, hub_legs 와 같은 구간 종류. 편도 노선은 out1·out2만).
    // 이전 기록의 direct | via 도 받아 그대로 표시한다(새로 쓰지 않음).
    // 편도 노선: 편도 달력 1인 최저 × N ≥ 기준이면 category out, pair_total_jpy 없음(넣으면 그 항목만 거절).
    // pair_total_jpy(선택, 왕복 노선의 category out/back 에만 — 다른 category 에 넣으면 그 항목만 거절): 생략할 때 더한 반대 방향의 가장 싼
    //   확정 편도 총액(엔화, 성인 N명 합계, × N 하지 않음). 리포트는 이 값을 "당시 근거"로 표시하고, 최종 판정은 이번 실행의
    //   반대 방향 확정 편도 최저로 다시 계산한다(그 방향 확정 편도가 없으면 이 값, 이 값도 없으면 0 → ⚠ 가 붙을 수 있음).
    // 구간(out1/out2/back1/back2)의 pair_total_jpy = 같은 방향 다른 구간의 확정 최저(preview hub.leg_best[다른 구간].min_jpy)
    //   + 반대 방향 확정 편도 최저(out_top/back_top 의 상세·notes 없는 행 최저, 직접 환승 조합 편도 포함). 편도 노선은 다른 구간만.
    //   성인 N명 합계라 × N 하지 않음. 리포트는 둘 다 이번 실행 값으로 다시 계산하고, 하나라도 없으면 "생략 근거 부족" ⚠.
    // lower_bound 는 달력 금액의 통화 그대로, 성인 1인 기준(달력이 N명 합계로 표시되면 ÷N, 판단 불가면 생략하지 말고 상세 검색). 세금·수하물 제외여도 됨. best_total_jpy 는 성인 N명 합계.
    // 생략 판단·리포트는 lower_bound(엔화) × N (+ pair_total_jpy) 를 기준과 비교한다. 조사 실패가 아니므로 failures 에 넣지 않는다.
  ],

  "failures": [
    {"target": "Thai VietJet 한국어 사이트", "reason": "페이지가 열리지 않음"}
  ]
}
```
