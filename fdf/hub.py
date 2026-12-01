"""韓国空港での直接乗り継ぎ: 区間航空券(片道 1 枚ずつ)を組み合わせて、通常の片道運賃と同じ形の「合成片道運賃」を作る。

区間航空券は results.json の hub_legs に記録し、検証・円換算は ingest.normalize_fares(validate_hub_leg)で行う。
組み合わせはレポート作成時(report.build_from_log / ingest.preview)にここで計算する(保存はしない)。
合成片道は report.rank / build_candidates / views.build に既存の片道と一緒に入れる。
市場間の価格差比較(itinerary_key)と既存の fares.json には混ぜない。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from .validate import CONFIDENCE_ORDER, HUB_LEG_LABEL, HUB_LEGS, JST, SELF_TRANSFER_WARNING
from .views import days_between

# 方向ごとの (1 番目の区間, 2 番目の区間)
PAIRS = {"out": ("out1", "out2"), "back": ("back1", "back2")}
OTHER_LEG = {"out1": "out2", "out2": "out1", "back1": "back2", "back2": "back1"}

# 空港 → 都市コード(区間の路線キー用)。同じ都市に複数空港がある所だけ書き、それ以外は空港コードをそのまま使う
AIRPORT_CITY = {"ICN": "SEL", "GMP": "SEL"}


def city_of(airport: str) -> str:
    return AIRPORT_CITY.get(airport, airport)


def enabled(route) -> bool:
    """区間航空券を組み合わせる条件(検索計画にも使う)。"""
    return route.max_stops >= 1 and route.allow_self_transfer and bool(route.allowed_via)


def hub_keys(route) -> list[dict]:
    """区間ごとの路線キー。本路線(TYO-BKK が往復とも同じキー)と同じく方向のない 2 つ:
    out1・back2 → 出発地都市-乗り継ぎ都市(例 TYO-SEL)、out2・back1 → 乗り継ぎ都市-目的地都市(例 SEL-BKK)。
    片道路線は往路の 2 区間だけ。"""
    if not enabled(route):
        return []
    orig, dest = route.key.split("-")
    out = []
    for city in dict.fromkeys(city_of(a) for a in route.allowed_via):
        if city in (orig, dest):
            continue  # 出発地・目的地そのものの都市(例 TYO-SEL の SEL)は乗り継ぎ地にならない
        airports = [a for a in route.allowed_via if city_of(a) == city]
        rows = [("out1", f"{orig}-{city}", route.origin, airports), ("out2", f"{city}-{dest}", airports, route.destination)]
        if route.trip == "round":
            rows += [("back1", f"{city}-{dest}", route.destination, airports),
                     ("back2", f"{orig}-{city}", airports, route.origin)]
        out += [{"leg": leg, "key": key, "from": frm, "to": to} for leg, key, frm, to in rows]
    return out


def _local(value) -> datetime | None:
    """乗り継ぎ判定用の韓国現地時刻(時間帯なし)。韓国の空港どうしは同じ時間帯なので現地時刻のまま比べる。

    時間帯付きの値は +09:00 に直してから時間帯を外す。日付だけ(「T」なし)・読めない値は時刻なし(None)。"""
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(JST)
    return dt.replace(tzinfo=None)


def _segs(r: dict) -> list[dict]:
    return json.loads(r["segments_json"])


def _sum(values):
    return None if any(v is None for v in values) else sum(values)


def _compose(a: dict, b: dict, direction: str, minutes: int) -> dict:
    """区間航空券 2 枚を通常の片道運賃の行と同じ形にまとめる(総額は両方あるときだけ)。"""
    sa, sb = _segs(a), _segs(b)
    segments = sa + sb
    warnings: list[str] = []
    for t in (a, b):
        for w in json.loads(t["warnings"] or "[]"):
            if w not in warnings:
                warnings.append(w)
    hub_from, hub_to = sa[-1]["to"], sb[0]["from"]
    if hub_from != hub_to:
        warnings.append(f"공항 이동 필요({hub_from}→{hub_to})")
    warnings.append(SELF_TRANSFER_WARNING)
    via = [s["to"] for s in segments[:-1]]
    return {
        "id": f"hub-{direction}-{a['id']}-{b['id']}",
        "direction": direction, "trip": "one-way",
        "market": a["market"] if a["market"] == b["market"] else f"{a['market']}+{b['market']}",
        "site": f"{a['site']} + {b['site']}", "site_type": a["site_type"],
        "source_url": a["source_url"], "source_date": None, "observed_at": min(a["observed_at"], b["observed_at"]),
        "confidence": min((a["confidence"], b["confidence"]), key=lambda x: CONFIDENCE_ORDER.get(x, -1)),
        "depart_date": a["depart_date"], "return_date": None,
        "itinerary_key": None,  # 市場間の価格差比較の対象外
        "carriers": ",".join(sorted({s["carrier"] for s in segments})),
        "flight_nos": f"{a['flight_nos']}/{b['flight_nos']}",
        "stops": len(segments) - 1, "via": ",".join(via) or None, "self_transfer": 1,
        "segments_json": json.dumps(segments, ensure_ascii=False),
        "price": _sum([a["price_jpy"], b["price_jpy"]]), "currency": "JPY", "adults": a["adults"],
        "price_jpy": _sum([a["price_jpy"], b["price_jpy"]]), "fx_date": a.get("fx_date"),
        "baggage_included": None, "baggage_fee": None, "baggage_fee_jpy": None, "baggage_allowance": None,
        "fare_brand": None, "change_fee": None, "refund": None, "sale_id": None, "booking_url": None,
        "total_jpy": _sum([a["total_jpy"], b["total_jpy"]]),
        "warnings": json.dumps(warnings, ensure_ascii=False),
        # 構成する区間航空券(表示: リンク・元通貨・条件は 1 枚ごと)と乗り継ぎ情報
        "hub_parts": [a, b],
        "hub_transfer": {"from": hub_from, "to": hub_to, "minutes": minutes},
    }


def second_date(r: dict) -> str | None:
    """合成片道の 2 枚目の出発日が 1 枚目と違えば(韓国で 1 泊)その日付、同じなら None。"""
    d = r["hub_parts"][1]["depart_date"]
    return None if d == r["hub_parts"][0]["depart_date"] else d


def _has_all_flight_nos(t: dict) -> bool:
    return bool(t["flight_nos"]) and "?" not in t["flight_nos"].split("/")


def _dedupe(combos: list[dict]) -> tuple[list[dict], int]:
    """構成航空券の便名・日付がすべて同じ組み合わせ(例: 同じ便を日本/韓国サイトで記録)は 1 件だけ残す。

    残す順: 総額がある > 総額が安い > 確認段階が高い > 作った順(区間航空券の記録順で決まる)。
    便名が 1 つでも無い組み合わせは同じ便か判断できないので、そのまま残す。"""
    best: dict[tuple, int] = {}
    for i, c in enumerate(combos):
        if not all(_has_all_flight_nos(t) for t in c["hub_parts"]):
            continue
        key = (c["direction"],) + tuple((t["flight_nos"], t["depart_date"]) for t in c["hub_parts"])
        rank = (c["total_jpy"] is None, c["total_jpy"] or 0, -CONFIDENCE_ORDER.get(c["confidence"], -1), i)
        if key not in best or rank < best[key][0]:
            best[key] = (rank, i)
    drop = {i for i, c in enumerate(combos)
            if all(_has_all_flight_nos(t) for t in c["hub_parts"])} - {i for _, i in best.values()}
    return [c for i, c in enumerate(combos) if i not in drop], len(drop)


def combine(legs: list[dict], route) -> tuple[list[dict], dict]:
    """区間航空券から直接乗り継ぎの組み合わせ(合成片道運賃)を作る。

    条件(直接乗り継ぎの組み合わせだけ。1 枚の乗り継ぎ航空券・fares の self_transfer 運賃には適用しない):
    - 同じ空港: 1 枚目の到着 ~ 2 枚目の出発 ≥ min_connection_min
    - 空港移動(両方 allowed_via、例 GMP→ICN): ≥ min_connection_airport_change_min、「공항 이동 필요」警告
    - ≤ max_layover_hours(韓国で 1 泊可)。負なら不可
    - 到着空港と出発空港の都市が違えば不可(例 PUS 着 → ICN 発。同じ都市の GMP↔ICN は空港移動として可)
    - 1 枚目の到着・2 枚目の出発のどちらかの時刻が無ければ組み合わせない(info["no_time"] に残して表示する)
    - out_of_rule は 2 枚目の出発日が 1 枚目の到着日の当日~翌日の組(乗り継ぎ候補)のうち、上の条件で外れた件数だけ数える
    - 同じ便・同じ日付の組み合わせは 1 件だけ残す(_dedupe、info["same_flight"] に除いた件数)
    """
    combos: list[dict] = []
    info = {"legs": len(legs), "by_leg": {k: sum(1 for x in legs if x["leg"] == k) for k in HUB_LEGS},
            "combined": 0, "no_time": [], "out_of_rule": 0, "same_flight": 0}
    for direction, (k1, k2) in PAIRS.items():
        firsts = [x for x in legs if x["leg"] == k1]
        seconds = [x for x in legs if x["leg"] == k2]
        arrive = {x["id"]: _local(_segs(x)[-1].get("arrive")) for x in firsts}
        depart = {x["id"]: _local(_segs(x)[0].get("depart")) for x in seconds}
        info["no_time"] += [(x, "도착 시각 없음") for x in firsts if arrive[x["id"]] is None]
        info["no_time"] += [(x, "출발 시각 없음") for x in seconds if depart[x["id"]] is None]
        for a in firsts:
            for b in seconds:
                arr, dep = arrive[a["id"]], depart[b["id"]]
                if arr is None or dep is None:
                    continue
                if not 0 <= (dep.date() - arr.date()).days <= 1:
                    # 2 枚目の出発日が 1 枚目の到着日(現地)の当日~翌日でない組は乗り継ぎ候補にならない(件数にも数えない)。
                    # 到着日基準なので、最大 24 時間の待ち時間規則より狭くならない(夜行便で翌日着 → その翌日発も候補)
                    continue
                minutes = int((dep - arr).total_seconds() // 60)
                hub_from, hub_to = _segs(a)[-1]["to"], _segs(b)[0]["from"]
                need = route.min_connection_min if hub_from == hub_to else route.min_connection_airport_change_min
                if (city_of(hub_from) != city_of(hub_to) or minutes < 0 or minutes < need
                        or minutes > route.max_layover_hours * 60):
                    info["out_of_rule"] += 1
                    continue
                combos.append(_compose(a, b, direction, minutes))
    combos, info["same_flight"] = _dedupe(combos)
    info["combined"] = len(combos)
    return combos, info


# 2 番目の区間の出発日は 1 番目の区間の出発日 +SECOND_LEG_EXTRA_DAYS 日まで
# (1 枚目が夜行で翌日着 → 到着日の翌日に出発、待ち時間は max_layover_hours 以内)
SECOND_LEG_EXTRA_DAYS = 2


def leg_windows(route, inp: dict, input_window) -> dict[str, list[str]]:
    """区間ごとの対象日(入力日程)。2 番目の区間は入力日程の +SECOND_LEG_EXTRA_DAYS 日まで(韓国で 1 泊・夜行便)。"""
    out = {}
    for direction, (k1, k2) in PAIRS.items():
        win = input_window(route, inp, direction)
        if win is None:
            continue
        days = days_between(*win)
        out[k1] = days
        out[k2] = days + [(date.fromisoformat(days[-1]) + timedelta(days=i)).isoformat()
                          for i in range(1, SECOND_LEG_EXTRA_DAYS + 1)]
    return out


def leg_best(legs: list[dict], route, inp: dict, input_window) -> dict[str, dict]:
    """区間ごとの確定最安(総額あり・入力日程。2 番目の区間は入力日程の +2 日まで)。省略の下限の相手金額(pair)に使う。

    時間帯条件では絞らない(下限が低めになり、省略しにくい・⚠ が付きやすい安全側)。"""
    out = {}
    windows = leg_windows(route, inp, input_window)
    for leg, days in windows.items():
        last_input = windows[PAIRS["out" if leg.startswith("out") else "back"][0]][-1]
        by_date = []
        for d in days:
            totals = [x["total_jpy"] for x in legs if x["leg"] == leg and x["depart_date"] == d and x["total_jpy"] is not None]
            if totals:
                # days_after_input = 入力日程の最終日から何日後か(2 番目の区間だけ 1・2 がある。入力日程の中は 0)
                by_date.append({"date": d, "days_after_input": max(0, (date.fromisoformat(d) - date.fromisoformat(last_input)).days),
                                "total_jpy": min(totals)})
        out[leg] = {"by_date": by_date, "min_jpy": min((x["total_jpy"] for x in by_date), default=None)}
    return out


def info_lines(info: dict, route, flights_text) -> list[str]:
    """レポートの「직접 환승 구간 항공권」節の行(Markdown/HTML 共通)。"""
    by = info["by_leg"]
    lines = [f"구간 항공권 {info['legs']}건 (가는 편 1구간 {by['out1']} · 2구간 {by['out2']}"
             + (f", 오는 편 1구간 {by['back1']} · 2구간 {by['back2']}" if route.trip == "round" else "")
             + f") → 직접 환승 조합 {info['combined']}건",
             f"조합 조건: 같은 공항 환승 {route.min_connection_min}분 이상, 공항 이동(예: GMP→ICN) "
             f"{route.min_connection_airport_change_min}분 이상(같은 도시 공항끼리만, 예: 부산↔인천 불가), "
             f"대기 {route.max_layover_hours}시간 이하 (한국 현지 시각 그대로 비교)"]
    if info["out_of_rule"]:
        lines.append(f"환승 조건 밖이라 조합하지 않은 쌍 {info['out_of_rule']}건 (2구간 출발이 1구간 당일~다음 날인 쌍 중)")
    if info["same_flight"]:
        lines.append(f"같은 편·같은 날짜 조합 중복 {info['same_flight']}건 제외 (총액 최저 1건만 표시)")
    if info["no_time"]:
        items = "; ".join(f"{HUB_LEG_LABEL[x['leg']]} {flights_text(x)} {x['depart_date'][5:]}({why})"
                          for x, why in info["no_time"])
        lines.append(f"⚠ 시각 미확인으로 조합하지 못한 구간 항공권 {len(info['no_time'])}건: {items}")
    return lines
