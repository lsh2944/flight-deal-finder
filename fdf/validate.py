"""Claude が書いた結果 JSON の検証と正規化。条件に合わないものは理由付きで拒否する。"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

from .config import Route

JST = timezone(timedelta(hours=9))
CURRENCIES = {"JPY", "KRW", "THB", "USD", "MYR"}
MARKETS = {"JP", "KR", "TH", "OTHER"}
SITE_TYPES = {"airline", "ota", "metasearch", "news"}
CONFIDENCE = {"final", "page", "snippet"}  # final = 個人情報入力直前の最終金額画面で確認
# 確認段階の高さ(重複の残す側・組み合わせの確認段階・同額の並び順で共通に使う)
CONFIDENCE_ORDER = {"snippet": 0, "page": 1, "final": 2}
# 別々の航空券を直接乗り継ぐ組み合わせの警告(fares の self_transfer 運賃と区間航空券の組み合わせで共通)
SELF_TRANSFER_WARNING = "직접 환승: 지연 시 보상 없음·수하물 재위탁 필요 가능"
SALE_STATUSES = {"active", "ended", "upcoming"}


class ValidationError(Exception):
    pass


def parse_dt(value: str, field: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} 형식 오류: {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=JST)  # タイムゾーン無しは JST とみなす
    return dt


def iso_jst(dt: datetime) -> str:
    """DB 内の文字列比較が成り立つよう、日時は JST・秒精度に統一して保存する。"""
    return dt.astimezone(JST).isoformat(timespec="seconds")


def parse_date(value, field: str, required: bool = True) -> date | None:
    if value in (None, ""):
        if required:
            raise ValidationError(f"{field} 누락")
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} 형식 오류: {value!r}")


def _require(d: dict, keys: list[str], kind: str) -> None:
    missing = [k for k in keys if d.get(k) in (None, "")]
    if missing:
        raise ValidationError(f"{kind} 필수 항목 누락: {', '.join(missing)}")


def as_items(payload, key: str, reject) -> list:
    """payload[key] をリストとして返す。payload やリストの形が違えば理由付きで拒否し空にする(実行は止めない)。"""
    if not isinstance(payload, dict):
        reject("results", key, "results.json 최상위가 객체가 아님")
        return []
    v = payload.get(key)
    if v is None:
        return []
    if not isinstance(v, list):
        reject("results", key, f"{key} 는 배열이어야 합니다: {type(v).__name__}")
        return []
    return v


def failures_of(payload, reject) -> list[dict]:
    """調査失敗の一覧。オブジェクトでない項目は拒否する。"""
    out = []
    for x in as_items(payload, "failures", reject):
        if isinstance(x, dict):
            out.append({"target": str(x.get("target", "?")), "reason": str(x.get("reason", "?"))})
        else:
            reject("failure", "?", f"조사 실패 항목이 객체가 아님: {x!r}")
    return out


def _finite(v: float, field: str) -> float:
    if not math.isfinite(v):
        raise ValidationError(f"{field} 가 유한한 수가 아님: {v!r}")
    return v


def _check_segments_shape(segs, label: str) -> None:
    """区間リストの形(オブジェクトの配列、主要項目は文字列)だけを先に確かめる。"""
    if segs is None:
        return
    if not isinstance(segs, list):
        raise ValidationError(f"{label} 는 배열이어야 합니다")
    for i, s in enumerate(segs):
        if not isinstance(s, dict):
            raise ValidationError(f"{label} {i + 1}번째 구간이 객체가 아님: {s!r}")
        for k in ("carrier", "from", "to", "flight_no", "depart", "arrive"):
            if s.get(k) is not None and not isinstance(s[k], str):
                raise ValidationError(f"{label} {i + 1}번째 구간 {k} 형식 오류: {s[k]!r}")


def _check_url(url: str, field: str = "source_url") -> None:
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise ValidationError(f"{field} 이 URL 이 아님: {url!r}")


def _check_leg(segs, start_set: list[str], end_set: list[str], route: Route, label: str, warnings: list[str]) -> tuple[int, list[str]]:
    """片道分の区間リストを検証し (経由数, 経由空港) を返す。"""
    if not isinstance(segs, list) or not segs:
        raise ValidationError(f"{label} 구간이 비어 있음")
    for i, s in enumerate(segs):
        _require(s, ["carrier", "from", "to"], f"{label} 구간{i + 1}")
    if segs[0]["from"] not in start_set:
        raise ValidationError(f"{label} 출발 공항 {segs[0]['from']} 이(가) 노선 조건 {start_set} 밖")
    if segs[-1]["to"] not in end_set:
        raise ValidationError(f"{label} 도착 공항 {segs[-1]['to']} 이(가) 노선 조건 {end_set} 밖")
    for a, b in zip(segs, segs[1:]):
        if a["to"] != b["from"]:
            # 空港間移動(例: HND着→NRT発)を伴う組み合わせは区間の連続性が崩れる
            warnings.append(f"{label}: {a['to']} 도착 후 {b['from']} 출발(공항 이동 필요)")
    stops = len(segs) - 1
    if stops > route.max_stops:
        raise ValidationError(f"{label} 경유 {stops}회 > 허용 {route.max_stops}회")
    via = [s["to"] for s in segs[:-1]]
    if route.allowed_via:
        bad = [v for v in via if v not in route.allowed_via]
        if bad:
            raise ValidationError(f"{label} 허용되지 않은 경유지 {bad} (허용: {route.allowed_via})")
    # 乗継時間チェック(時刻があるときのみ)
    for a, b in zip(segs, segs[1:]):
        if a.get("arrive") and b.get("depart"):
            gap = parse_dt(b["depart"], "depart") - parse_dt(a["arrive"], "arrive")
            minutes = gap.total_seconds() / 60
            if minutes < 0:
                raise ValidationError(f"{label} 환승 시각 역전 ({a['to']})")
            if minutes > route.max_layover_hours * 60:
                raise ValidationError(f"{label} {a['to']} 환승 대기 {minutes / 60:.1f}시간 > {route.max_layover_hours}시간")
        elif stops:
            warnings.append(f"{label}: 환승 시간 미확인")
    return stops, via


def _fare_head(raw: dict, route: Route, now: datetime, snippet_max_age_days: int, warnings: list[str],
               kind: str = "운임") -> tuple:
    """運賃・区間航空券に共通する前半の検証(必須項目・出典・確認時刻・価格・人数)。
    (source_date, observed, price, adults) を返す。"""
    _require(raw, ["market", "site", "site_type", "source_url", "observed_at", "confidence",
                   "trip", "depart_date", "segments", "price", "currency"], kind)
    _check_segments_shape(raw["segments"], "segments")
    _check_segments_shape(raw.get("return_segments"), "return_segments")
    if raw["market"] not in MARKETS:
        raise ValidationError(f"market 값 오류: {raw['market']}")
    if raw["site_type"] not in SITE_TYPES:
        raise ValidationError(f"site_type 값 오류: {raw['site_type']}")
    if raw["confidence"] not in CONFIDENCE:
        raise ValidationError(f"confidence 값 오류: {raw['confidence']}")
    if raw["currency"] not in CURRENCIES:
        raise ValidationError(f"지원하지 않는 통화: {raw['currency']}")
    _check_url(raw["source_url"])
    observed = parse_dt(raw["observed_at"], "observed_at")
    if observed > now + timedelta(hours=1):
        raise ValidationError("observed_at 이 미래 시각")
    source_date = parse_date(raw.get("source_date"), "source_date", required=False)
    if source_date and (now.date() - source_date).days > snippet_max_age_days:
        raise ValidationError(f"출처 게시일 {source_date} 이(가) {snippet_max_age_days}일보다 오래됨")
    if raw["confidence"] == "snippet" and not source_date:
        warnings.append("검색 결과 요약 기준·게시일 미확인")

    try:
        price = float(raw["price"])
    except (TypeError, ValueError):
        raise ValidationError(f"price 형식 오류: {raw['price']!r}")
    _finite(price, "price")
    if price <= 0:
        raise ValidationError("price 가 0 이하")
    adults = _fare_adults(raw.get("adults"), route.adults)
    return source_date, observed, price, adults


def _fare_tail(raw: dict, route: Route, warnings: list[str]) -> tuple:
    """運賃・区間航空券に共通する後半の検証(手荷物・予約リンク・変更/払戻・運賃種別)。
    (bag_inc, allowance, booking, brand, bag_fee) を返す。"""
    includes = raw.get("price_includes") or {}
    if not isinstance(includes, dict):
        raise ValidationError(f"price_includes 는 객체여야 합니다: {includes!r}")
    bag_inc = includes.get("checked_bag")
    allowance = _validate_allowance(raw.get("baggage_allowance"))
    if allowance is not None:
        has_checked = (allowance.get("checked_pieces") or 0) > 0 or (allowance.get("checked_kg") or 0) > 0
        if bag_inc is not None and bool(bag_inc) != has_checked:
            warnings.append("price_includes.checked_bag 와 baggage_allowance 가 다름 → 허용량 기준으로 판단")
        if "checked_pieces" in allowance or "checked_kg" in allowance:
            bag_inc = has_checked  # 許容量が書かれていればそれを優先する
        kg = allowance.get("checked_kg")
        if has_checked and kg is not None and route.baggage_kg and kg < route.baggage_kg:
            warnings.append(f"위탁 수하물 허용량 {kg:g}kg < 기준 {route.baggage_kg}kg")
    booking = raw.get("booking_url")
    if booking is not None:
        _check_url(booking, "booking_url")  # 予約リンク(日付入りでも可、個人情報は含めない)
    for key in ("change_fee", "refund"):
        v = raw.get(key)
        if v is not None and not isinstance(v, (str, int, float)):
            raise ValidationError(f"{key} 형식 오류: {v!r}")
    brand = raw.get("fare_brand")
    if brand is not None and not isinstance(brand, str):
        raise ValidationError(f"fare_brand 형식 오류: {brand!r}")
    bag_fee = raw.get("baggage_fee")
    if bag_fee is not None:
        try:
            bag_fee = float(bag_fee)
        except (TypeError, ValueError):
            raise ValidationError(f"baggage_fee 형식 오류: {bag_fee!r}")
        _finite(bag_fee, "baggage_fee")
        if bag_fee < 0:
            raise ValidationError("baggage_fee 가 음수")
    if includes.get("taxes") is False:
        warnings.append("세금·유류할증료 미포함 가격")
    return bag_inc, allowance, booking, brand, bag_fee


def _fare_record(raw: dict, *, direction: str, trip: str, dep: date, ret: date | None, segments: list,
                 stops: int, via: list[str], self_transfer: bool, head: tuple, tail: tuple,
                 itinerary_key: str | None, flight_str: str, warnings: list[str]) -> dict:
    source_date, observed, price, adults = head
    bag_inc, allowance, booking, brand, bag_fee = tail
    return {
        "direction": direction,
        "market": raw["market"],
        "site": raw["site"],
        "site_type": raw["site_type"],
        "source_url": raw["source_url"],
        "source_date": source_date.isoformat() if source_date else None,
        "observed_at": iso_jst(observed),
        "confidence": raw["confidence"],
        "trip": trip,
        "depart_date": dep.isoformat(),
        "return_date": ret.isoformat() if ret else None,
        "itinerary_key": itinerary_key,
        "carriers": ",".join(sorted({s["carrier"] for s in segments})),
        "flight_nos": flight_str,
        "stops": stops,
        "via": ",".join(via) or None,
        "self_transfer": int(self_transfer),
        "segments": segments,
        "price": price,
        "currency": raw["currency"],
        "adults": adults,
        "baggage_included": None if bag_inc is None else int(bool(bag_inc)),
        "baggage_fee": bag_fee,
        "baggage_allowance": allowance,
        "fare_brand": brand,
        "change_fee": raw.get("change_fee"),
        "refund": raw.get("refund"),
        "sale_id": raw.get("sale_id") or None,
        "booking_url": booking,
        "warnings": warnings,
    }


def validate_fare(raw: dict, route: Route, now: datetime, snippet_max_age_days: int) -> dict:
    warnings: list[str] = []
    if not isinstance(raw, dict):
        raise ValidationError(f"운임 항목이 객체가 아님: {raw!r}")
    head = _fare_head(raw, route, now, snippet_max_age_days, warnings)

    trip = raw["trip"]
    if trip not in ("round", "one-way"):
        raise ValidationError(f"trip 값 오류: {trip}")
    if trip != route.trip:
        # 往復設定でも片道2枚の組み合わせ比較のため片道は受け付ける(逆は不可)
        if not (route.trip == "round" and trip == "one-way"):
            raise ValidationError(f"노선은 {route.trip} 인데 운임은 {trip}")

    dep = parse_date(raw["depart_date"], "depart_date")
    if dep < now.date():
        raise ValidationError(f"출발일 {dep} 이(가) 이미 지남")

    # 片道は往路(出発地→目的地)と復路(目的地→出発地)の両方を受け付ける
    direction = "out"
    if trip == "one-way" and isinstance(raw["segments"], list) and raw["segments"] \
            and raw["segments"][0].get("from") in route.destination:
        direction = "back"

    if route.depart_start and route.depart_end:
        lo = date.fromisoformat(route.depart_start) - timedelta(days=route.flex_days)
        hi = date.fromisoformat(route.depart_end) + timedelta(days=route.flex_days)
        if direction == "back":
            lo = lo + timedelta(days=route.stay_min_nights)
            hi = hi + timedelta(days=route.stay_max_nights)
        if not lo <= dep <= hi:
            raise ValidationError(f"출발일 {dep} 이(가) 설정 범위({lo}~{hi}) 밖")

    ret = None
    if direction == "out":
        stops, via = _check_leg(raw["segments"], route.origin, route.destination, route, "가는 편", warnings)
    else:
        stops, via = _check_leg(raw["segments"], route.destination, route.origin, route, "오는 편(편도)", warnings)
    segments = list(raw["segments"])
    if trip == "round":
        ret = parse_date(raw.get("return_date"), "return_date")
        nights = (ret - dep).days
        if not route.stay_min_nights <= nights <= route.stay_max_nights:
            raise ValidationError(f"체류 {nights}박이 설정({route.stay_min_nights}~{route.stay_max_nights}박) 밖")
        rstops, rvia = _check_leg(raw.get("return_segments"), route.destination, route.origin, route, "오는 편", warnings)
        stops = max(stops, rstops)
        via = via + rvia
        segments = segments + list(raw["return_segments"])

    self_transfer = bool(raw.get("self_transfer", False))
    if self_transfer:
        if not route.allow_self_transfer:
            raise ValidationError("직접 환승 조합은 노선 설정에서 허용되지 않음")
        warnings.append(SELF_TRANSFER_WARNING)

    tail = _fare_tail(raw, route, warnings)

    flight_nos = [s.get("flight_no") for s in segments]
    flight_str = "/".join(f or "?" for f in flight_nos)
    itinerary_key = None
    if all(flight_nos):
        itinerary_key = f"{trip}|{direction}|{dep}|{ret or ''}|{flight_str}"

    return _fare_record(raw, direction=direction, trip=trip, dep=dep, ret=ret, segments=segments, stops=stops,
                        via=via, self_transfer=self_transfer, head=head, tail=tail, itinerary_key=itinerary_key,
                        flight_str=flight_str, warnings=warnings)


# 韓国空港での直接乗り継ぎに使う区間航空券(片道 1 枚)の区間種別。
# out1 = 出発地→韓国、out2 = 韓国→目的地、back1 = 目的地→韓国、back2 = 韓国→出発地
HUB_LEGS = ("out1", "out2", "back1", "back2")
HUB_LEG_LABEL = {"out1": "가는 편 1구간(출발지→한국)", "out2": "가는 편 2구간(한국→목적지)",
                 "back1": "오는 편 1구간(목적지→한국)", "back2": "오는 편 2구간(한국→출발지)"}


def hub_leg_kind(segs: list[dict], route: Route) -> str:
    """区間航空券の種別を最初の出発空港と最後の到着空港で判別する。どれにも当たらない・複数当たるなら拒否。"""
    start, end = segs[0]["from"], segs[-1]["to"]
    via = route.allowed_via
    kinds = [k for k, ok in (("out1", start in route.origin and end in via),
                             ("out2", start in via and end in route.destination),
                             ("back1", start in route.destination and end in via),
                             ("back2", start in via and end in route.origin)) if ok]
    if len(kinds) != 1:
        raise ValidationError(f"구간 항공권 {start}→{end} 의 구간 종류를 정할 수 없음"
                              f"(출발지 {route.origin}·목적지 {route.destination} ↔ 허용 경유지 {via} 사이 편도만, 후보 {kinds})")
    return kinds[0]


def validate_hub_leg(raw: dict, route: Route, now: datetime, snippet_max_age_days: int) -> dict:
    """韓国空港で直接乗り継ぐための区間航空券(片道 1 枚)。項目の規則は運賃と同じで、空港・日付・経由数の条件だけ区間用。

    - 1 番目の区間(out1/back1)の日付はその方向の既存範囲、2 番目(out2/back2)は +2 日まで(韓国で 1 泊・夜行便の翌日着)。
    - 区間航空券自体の経由数 + 1(韓国での直接乗り継ぎ)が max_stops を超えれば拒否。
    - 組み合わせ(乗り継ぎ時間の判定)は fdf/hub.py がレポート作成時に行う。"""
    if not isinstance(raw, dict):
        raise ValidationError(f"구간 항공권 항목이 객체가 아님: {raw!r}")
    if not route.allow_self_transfer:
        raise ValidationError("직접 환승 조합은 노선 설정에서 허용되지 않음(allow_self_transfer = false)")
    if not route.allowed_via:
        raise ValidationError("허용 경유지(allowed_via)가 비어 있어 한국 공항 구간 항공권을 받지 않음")
    warnings: list[str] = []
    head = _fare_head(raw, route, now, snippet_max_age_days, warnings, "구간 항공권")
    if raw["trip"] != "one-way":
        raise ValidationError(f"구간 항공권은 편도(one-way)만: {raw['trip']!r}")
    if raw.get("return_segments") not in (None, []):
        # 区間航空券は片道 1 枚。復路の区間が書かれていれば往復航空券の取り違え
        raise ValidationError("구간 항공권에는 return_segments 를 넣지 않음(편도 1장만, 오는 편은 back1/back2 구간으로 따로 기록)")
    dep = parse_date(raw["depart_date"], "depart_date")
    if dep < now.date():
        raise ValidationError(f"출발일 {dep} 이(가) 이미 지남")
    segs = raw["segments"]
    if not isinstance(segs, list) or not segs:
        raise ValidationError("구간 항공권 구간이 비어 있음")
    for i, s in enumerate(segs):
        _require(s, ["carrier", "from", "to"], f"구간 항공권 구간{i + 1}")
    leg = hub_leg_kind(segs, route)
    if route.trip != "round" and leg.startswith("back"):
        raise ValidationError(f"편도 노선에는 오는 편 구간({leg})이 없음")
    direction = "out" if leg.startswith("out") else "back"
    if route.depart_start and route.depart_end:
        lo = date.fromisoformat(route.depart_start) - timedelta(days=route.flex_days)
        hi = date.fromisoformat(route.depart_end) + timedelta(days=route.flex_days)
        if direction == "back":
            lo = lo + timedelta(days=route.stay_min_nights)
            hi = hi + timedelta(days=route.stay_max_nights)
        if leg in ("out2", "back2"):
            # 韓国で 1 泊する組み合わせ。1 枚目が夜行で翌日着なら到着日の翌日(= 1 枚目の出発日 +2 日)に出発もありうる
            hi = hi + timedelta(days=2)
        if not lo <= dep <= hi:
            raise ValidationError(f"출발일 {dep} 이(가) 설정 범위({lo}~{hi}) 밖")
    stops = len(segs) - 1
    if stops + 1 > route.max_stops:
        raise ValidationError(f"구간 항공권 경유 {stops}회 + 한국 직접 환승 1회 > 허용 {route.max_stops}회")
    start_set, end_set = {"out1": (route.origin, route.allowed_via), "out2": (route.allowed_via, route.destination),
                          "back1": (route.destination, route.allowed_via),
                          "back2": (route.allowed_via, route.origin)}[leg]
    stops, via = _check_leg(segs, start_set, end_set, route, HUB_LEG_LABEL[leg], warnings)
    for i, s in enumerate(segs):
        # 乗り継ぎ時間の判定に使うので、書かれた時刻は形式を確かめる(無いのは可: 組み合わせ不可として表示)
        for k in ("depart", "arrive"):
            if s.get(k):
                parse_dt(s[k], f"구간{i + 1} {k}")
    tail = _fare_tail(raw, route, warnings)
    flight_str = "/".join(s.get("flight_no") or "?" for s in segs)
    rec = _fare_record(raw, direction=direction, trip="one-way", dep=dep, ret=None, segments=list(segs),
                       stops=stops, via=via, self_transfer=False, head=head, tail=tail,
                       itinerary_key=None,  # 市場間の価格差比較の対象外
                       flight_str=flight_str, warnings=warnings)
    rec["leg"] = leg
    return rec


def _fare_adults(v, route_adults: int) -> int:
    """運賃を検索した大人の人数。price は N 人分の合計なので、実行の人数と違えばその運賃だけ拒否する。
    人数の無い記録(旧形式)は実行が 1 人のときだけ 1 人として受け付ける。"""
    if v is None:
        if route_adults != 1:
            raise ValidationError(f"adults 누락: 이번 실행은 성인 {route_adults}명 기준이라 "
                                  "인원 미기재 운임은 받지 않음(성인 1명 실행만 생략 가능)")
        return 1
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValidationError(f"adults 형식 오류(정수): {v!r}")
    if v != route_adults:
        raise ValidationError(f"운임의 인원 성인 {v}명 ≠ 이번 실행 성인 {route_adults}명")
    return v


def _validate_allowance(a) -> dict | None:
    """手荷物許容量 {checked_pieces, checked_kg, carry_on_kg}(すべて任意・0以上)。"""
    if a is None:
        return None
    if not isinstance(a, dict):
        raise ValidationError(f"baggage_allowance 는 객체여야 합니다: {a!r}")
    unknown = set(a) - {"checked_pieces", "checked_kg", "carry_on_kg"}
    if unknown:
        raise ValidationError(f"baggage_allowance 에 알 수 없는 키: {sorted(unknown)}")
    out = {}
    for k, v in a.items():
        if v is None:
            continue
        try:
            num = float(v)
        except (TypeError, ValueError):
            raise ValidationError(f"baggage_allowance.{k} 형식 오류: {v!r}")
        _finite(num, f"baggage_allowance.{k}")
        if num < 0:
            raise ValidationError(f"baggage_allowance.{k} 가 음수")
        if k == "checked_pieces" and num != int(num):
            raise ValidationError(f"baggage_allowance.checked_pieces 는 정수여야 합니다: {v!r}")
        out[k] = int(num) if k == "checked_pieces" else num
    return out


def validate_sale(raw: dict, today: date) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError(f"특가 항목이 객체가 아님: {raw!r}")
    _require(raw, ["sale_id", "airline", "name", "market", "source_url", "verified_at"], "특가")
    if raw["market"] not in MARKETS:
        raise ValidationError(f"market 값 오류: {raw['market']}")
    _check_url(raw["source_url"])
    verified = parse_dt(raw["verified_at"], "verified_at")
    s = parse_date(raw.get("sale_start"), "sale_start", required=False)
    e = parse_date(raw.get("sale_end"), "sale_end", required=False)
    if s and e and e < s:
        raise ValidationError("sale_end 가 sale_start 보다 앞섬")
    ts = parse_date(raw.get("travel_start"), "travel_start", required=False)
    te = parse_date(raw.get("travel_end"), "travel_end", required=False)
    if ts and te and te < ts:
        raise ValidationError("travel_end 가 travel_start 보다 앞섬")
    if not s and not e:
        raise ValidationError("sale_start 와 sale_end 가 모두 없음(기간 미상 특가는 저장하지 않음)")
    # 状態は日付から決める(申告値より日付を優先し、終了済みを進行中として残さない)
    if e and e < today:
        status = "ended"
    elif s and s > today:
        status = "upcoming"
    else:
        status = "active"
    price = raw.get("from_price")
    currency = raw.get("currency")
    if price is not None:
        try:
            price = _finite(float(price), "from_price")
        except (TypeError, ValueError):
            raise ValidationError(f"from_price 형식 오류: {price!r}")
        if price <= 0:
            raise ValidationError("from_price 가 0 이하")
        if currency not in CURRENCIES:
            raise ValidationError(f"from_price 통화 오류: {currency}")
    covers = raw.get("covers_route")
    return {
        "sale_id": raw["sale_id"],
        "airline": raw["airline"],
        "name": raw["name"],
        "market": raw["market"],
        "sale_start": s.isoformat() if s else None,
        "sale_end": e.isoformat() if e else None,
        "travel_start": ts.isoformat() if ts else None,
        "travel_end": te.isoformat() if te else None,
        "covers_route": None if covers is None else int(bool(covers)),
        "from_price": price,
        "currency": currency if price is not None else None,
        "source_url": raw["source_url"],
        "official": int(bool(raw.get("official", False))),
        "status": status,
        "verified_at": iso_jst(verified),
    }


def _positive_number(value, field: str) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} 형식 오류: {value!r}")
    if not math.isfinite(v) or v <= 0:
        raise ValidationError(f"{field} 가 양수가 아님: {value!r}")
    return v


def validate_pruned(raw: dict) -> dict:
    """運賃カレンダーの最安(下限)が推奨組み合わせ TOP N 最下位の総額以上だったため詳細検索を省略した記録。

    片道(category out/back)は、反対方向の確定片道総額 pair_total_jpy(大人 N 人分・円)を下限に足して比べる。
    区間航空券(category out1/out2/back1/back2)は、同じ方向のもう一方の区間の確定最安 + 反対方向の確定片道最安
    (片道路線は同じ方向のもう一方の区間だけ)を pair_total_jpy に入れる。"""
    if not isinstance(raw, dict):
        raise ValidationError(f"생략 기록 형식 오류: {raw!r}")
    _require(raw, ["airline", "dates", "lower_bound", "currency", "best_total_jpy", "source_url"], "생략 기록")
    for key in ("airline", "dates"):
        if not isinstance(raw[key], str):
            raise ValidationError(f"{key} 형식 오류: {raw[key]!r}")
    if raw["currency"] not in CURRENCIES:
        raise ValidationError(f"지원하지 않는 통화: {raw['currency']}")
    _check_url(raw["source_url"])
    category = _category(raw.get("category"))
    if raw.get("pair_total_jpy") is not None and category not in ("out", "back") + HUB_LEGS:
        # 反対方向の金額を足すのは片道・区間航空券の省略だけ(往復・旧区分に付いていれば記録の取り違え)
        raise ValidationError(f"pair_total_jpy 는 category out/back 에만(직접 환승 구간 out1/out2/back1/back2 포함): "
                              f"category={category!r}")
    return {
        "airline": raw["airline"],
        "dates": raw["dates"],
        "lower_bound": _positive_number(raw["lower_bound"], "lower_bound"),
        "currency": raw["currency"],
        "best_total_jpy": _positive_number(raw["best_total_jpy"], "best_total_jpy"),
        "source_url": raw["source_url"],
        "note": str(raw.get("note") or ""),
        "category": category,
        "pair_total_jpy": (None if raw.get("pair_total_jpy") is None
                           else _positive_number(raw["pair_total_jpy"], "pair_total_jpy")),
    }


def _category(v) -> str:
    """省略記録の区分: round(往復の詳細検索) / out・back(その方向の片道詳細検索) / out1・out2・back1・back2(区間航空券)。
    direct・via は旧形式(直行/韓国経由の区分別 TOP の時代)の記録なので受け付けてそのまま表示する。
    無い記録は旧基準(区分なし 1位)なので None のまま残す。"""
    if v in (None, ""):
        return None
    if v not in PRUNED_CATEGORIES:
        raise ValidationError(f"category 는 {'/'.join(PRUNED_CATEGORIES)}: {v!r}")
    return v


PRUNED_CATEGORIES = ("round", "out", "back", "direct", "via") + HUB_LEGS
FARE_BASES = ("one-way", "round-split")


def validate_calendar(raw: dict) -> dict:
    """運賃カレンダーの日別最安(片道1方向)。周辺日程の推定(≈)と方向別 TOP(片道運賃基準のみ)に使い、推奨組み合わせ TOP N には入れない。"""
    if not isinstance(raw, dict):
        raise ValidationError(f"달력 항목이 객체가 아님: {raw!r}")
    _require(raw, ["airline", "direction", "date", "price", "currency", "source_url"], "달력")
    if not isinstance(raw["airline"], str):
        raise ValidationError(f"airline 형식 오류: {raw['airline']!r}")
    if raw["direction"] not in ("out", "back"):
        raise ValidationError(f"direction 은 out/back: {raw['direction']!r}")
    d = parse_date(raw["date"], "date")
    if raw["currency"] not in CURRENCIES:
        raise ValidationError(f"지원하지 않는 통화: {raw['currency']}")
    _check_url(raw["source_url"])
    stops = raw.get("stops", 0)
    if stops not in (0, 1) or isinstance(stops, bool):
        raise ValidationError(f"stops 는 0(직항) 또는 1(경유): {stops!r}")
    booking = raw.get("booking_url")
    if booking is not None:
        _check_url(booking, "booking_url")
    # one-way = 片道運賃のカレンダー(他社と組み合わせ可) / round-split = 往復検索の中の方向別金額(同じ航空会社どうしだけ)。
    # 記録のない旧データは round-split とみなす(単独購入できない価格を混ぜない)
    basis = raw.get("fare_basis")
    if basis is None:
        basis = "round-split"
    elif basis not in FARE_BASES:
        raise ValidationError(f"fare_basis 는 {'/'.join(FARE_BASES)}: {basis!r}")
    return {
        "airline": raw["airline"], "direction": raw["direction"], "date": d.isoformat(), "fare_basis": basis,
        "price": _positive_number(raw["price"], "price"), "currency": raw["currency"], "stops": stops,
        "taxes_included": raw.get("taxes_included") if isinstance(raw.get("taxes_included"), bool) else None,
        "bag_included": raw.get("bag_included") if isinstance(raw.get("bag_included"), bool) else None,
        "source_url": raw["source_url"], "booking_url": booking,
    }
