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
      "trip": "round",                    // round | one-way
      "depart_date": "2027-02-10",
      "return_date": "2027-02-15",        // round 일 때 필수
      "segments": [                       // 가는 편 (one-way 오는 편이면 BKK→NRT 처럼 역방향)
        {"carrier": "ZG", "flight_no": "ZG51", "from": "NRT", "to": "BKK",
         "depart": "2027-02-10T17:00", "arrive": "2027-02-10T22:00"}   // 시각은 알 때만
      ],
      "return_segments": [                // round 일 때 필수
        {"carrier": "ZG", "flight_no": "ZG52", "from": "BKK", "to": "NRT"}
      ],
      "price": 52000,                     // 표시 통화 그대로 (전체 일정·1인 기준)
      "currency": "JPY",                  // JPY | KRW | THB | USD
      "price_includes": {"checked_bag": false, "taxes": true},
      "baggage_fee": 9000,                // 전체 일정 수하물 요금(같은 통화). 모르면 null
      "baggage_allowance": {"checked_pieces": 2, "checked_kg": 23, "carry_on_kg": 7},
                                          // 선택. 화면에 나온 허용량. 위탁 없음은 checked_pieces: 0. 적으면 price_includes.checked_bag 보다 우선
      "fare_brand": "Economy Special",    // 선택. 운임 등급 이름(Eco, Standard, Saver 등)
      "change_fee": 10000,                // 선택. 변경 수수료(숫자=엔, 0=무료) 또는 문자열("차액만", "불가")
      "refund": "불가",                    // 선택. 환불 수수료(숫자) 또는 문자열("불가", "바우처")
      "self_transfer": false,             // 서로 다른 항공권을 직접 이어 타는 조합이면 true
      "sale_id": "zg-2026-12-sale"        // 특가 운임이면 sales 의 sale_id, 아니면 null
    }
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

  "pruned": [
    {"airline": "Eastar Jet", "dates": "2027-02-06 / 2027-02-09", "lower_bound": 410800, "currency": "KRW",
     "best_total_jpy": 77840, "source_url": "https://...", "note": "가는 날+오는 날 달력 최저 합"}
    // 달력 최저가(하한)가 그 시점 1위 총액(best_total_jpy, preview 기준) 이상이라 상세 검색을 생략한 항공사·날짜.
    // lower_bound 는 달력에 보인 그대로의 금액·통화(세금·수하물 제외여도 됨). 조사 실패가 아니므로 failures 에 넣지 않는다.
  ],

  "failures": [
    {"target": "Thai VietJet 한국어 사이트", "reason": "페이지가 열리지 않음"}
  ]
}
```
